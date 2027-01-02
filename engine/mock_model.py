"""A stand-in for the APIs of Anthropic and OpenAI, for tests and benchmarks.

It answers the first request of a conversation with one shell command and the next with a line
of text. It records every request and refuses those without the expected key.
"""
import gzip
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def sse(events):
    return b''.join(f'event: {e["type"]}\ndata: {json.dumps(e)}\n\n'.encode() for e in events)


def anthropic(body, command):
    done = any(isinstance(m.get('content'), list) and any(c.get('type') == 'tool_result' for c in m['content']) for m in body.get('messages', []))
    tools = [t.get('name') for t in body.get('tools', [])]
    if 'Bash' in tools and not done:
        block = {'type': 'tool_use', 'id': 'toolu_1', 'name': 'Bash', 'input': {}}
        delta = {'type': 'input_json_delta', 'partial_json': json.dumps({'command': command, 'description': 'mock'})}
        stop = 'tool_use'
    else:
        block, delta, stop = {'type': 'text', 'text': ''}, {'type': 'text_delta', 'text': 'Mock is done.'}, 'end_turn'
    msg = {'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': body.get('model', 'mock'), 'content': [],
           'stop_reason': None, 'stop_sequence': None, 'usage': {'input_tokens': 10, 'output_tokens': 1}}
    if not body.get('stream'):
        full = {'type': 'text', 'text': 'Mock is done.'} if stop == 'end_turn' else {**block, 'input': json.loads(delta['partial_json'])}
        return 'application/json', json.dumps({**msg, 'content': [full], 'stop_reason': stop}).encode()
    return 'text/event-stream', sse([
        {'type': 'message_start', 'message': msg},
        {'type': 'content_block_start', 'index': 0, 'content_block': block},
        {'type': 'content_block_delta', 'index': 0, 'delta': delta},
        {'type': 'content_block_stop', 'index': 0},
        {'type': 'message_delta', 'delta': {'stop_reason': stop, 'stop_sequence': None}, 'usage': {'output_tokens': 5}},
        {'type': 'message_stop'}])


def flat(tools):
    for t in tools or []:
        yield t
        yield from flat(t.get('tools'))


def openai(body, command):
    items = body.get('input') if isinstance(body.get('input'), list) else []
    done = any(str(i.get('type', '')).endswith('_call_output') for i in items)
    tools = {t.get('name'): t for t in flat(body.get('tools'))}
    for i in items:
        tools.update({t.get('name'): t for t in flat(i.get('tools'))})
    item = {'type': 'message', 'id': 'msg_1', 'role': 'assistant', 'status': 'completed',
            'content': [{'type': 'output_text', 'text': 'Mock is done.', 'annotations': []}]}
    if not done:
        call = {'type': 'function_call', 'id': 'fc_1', 'call_id': 'call_1', 'status': 'completed'}
        if 'exec_command' in tools:
            item = {**call, 'name': 'exec_command', 'arguments': json.dumps({'cmd': command})}
        elif 'shell_command' in tools:
            item = {**call, 'name': 'shell_command', 'arguments': json.dumps({'command': command})}
        elif 'shell' in tools:
            item = {**call, 'name': 'shell', 'arguments': json.dumps({'command': ['bash', '-lc', command]})}
        elif 'exec' in tools:
            item = {'type': 'custom_tool_call', 'id': 'ctc_1', 'call_id': 'call_1', 'name': 'exec', 'status': 'completed',
                    'input': f'text((await tools.exec_command({{cmd: {json.dumps(command)}}})).output);'}
    usage = {'input_tokens': 10, 'input_tokens_details': {'cached_tokens': 0}, 'output_tokens': 5,
             'output_tokens_details': {'reasoning_tokens': 0}, 'total_tokens': 15}
    return 'text/event-stream', sse([
        {'type': 'response.created', 'response': {'id': 'resp_1'}},
        {'type': 'response.output_item.done', 'output_index': 0, 'item': item},
        {'type': 'response.completed', 'response': {'id': 'resp_1', 'usage': usage}}])


class Mock:
    def __init__(self, key, command='echo made-by-mock > mock.txt', context=None):
        self.key, self.command, self.seen = key, command, []
        self.gate = threading.Event()
        self.gate.set()
        mock = self

        class H(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'
            timeout = 60  # Ends handlers of idle connections.

            def log_message(self, *a):
                pass

            def reply(self, code, kind, data):
                self.send_response(code)
                self.send_header('content-type', kind)
                self.send_header('content-length', str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def handle_any(self):
                raw = self.rfile.read(int(self.headers.get('content-length') or 0))
                if self.headers.get('content-encoding') == 'gzip':
                    raw = gzip.decompress(raw)
                key = self.headers.get('x-api-key') or (self.headers.get('authorization') or '').removeprefix('Bearer ')
                try:
                    body = json.loads(raw) if raw else {}
                except ValueError:
                    body = {}
                path = self.path.split('?')[0]
                mock.seen.append({'method': self.command, 'path': path, 'key': key, 'headers': dict(self.headers), 'body': body})
                if key != mock.key:
                    return self.reply(401, 'application/json', b'{"error":{"message":"wrong key"}}')
                if path == '/v1/models/echo':
                    return self.reply(200, 'text/plain', f'your key is {key}'.encode())
                if path == '/v1/models/slow':
                    self.send_response(200)
                    self.send_header('content-type', 'text/event-stream')
                    self.send_header('transfer-encoding', 'chunked')
                    self.end_headers()
                    self.wfile.write(b'7\r\nfirst\n\n\r\n')
                    self.wfile.flush()
                    mock.gate.wait(20)
                    self.wfile.write(b'6\r\nlast\n\n\r\n0\r\n\r\n')
                    return
                if path.startswith('/v1/models/bytes-'):
                    n = int(path.rsplit('-', 1)[1])
                    self.send_response(200)
                    self.send_header('content-length', str(n))
                    self.end_headers()
                    block = b'x' * (1 << 20)
                    while n > 0:
                        k = min(n, len(block))
                        self.wfile.write(block[:k])
                        n -= k
                    return
                if path.startswith('/v1/models'):
                    return self.reply(200, 'application/json', b'{"object":"list","data":[],"models":[],"has_more":false}')
                if path.endswith('count_tokens'):
                    return self.reply(200, 'application/json', b'{"input_tokens":10}')
                if path == '/v1/messages':
                    return self.reply(200, *anthropic(body, mock.command))
                if path == '/v1/responses':
                    return self.reply(200, *openai(body, mock.command))
                self.reply(404, 'application/json', b'{"error":{"message":"unknown"}}')

            do_GET = do_POST = handle_any

        class S(ThreadingHTTPServer):
            daemon_threads = True
            request_queue_size = 128

            def handle_error(self, *a):
                pass

        self.server = S(('127.0.0.1', 0), H)
        if context:
            self.server.socket = context.wrap_socket(self.server.socket, server_side=True)
        self.port = self.server.server_address[1]
        self.url = f'{"https" if context else "http"}://127.0.0.1:{self.port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.gate.set()
        self.server.shutdown()
        self.server.server_close()

