// Runs boxcrane in the page. Nothing is downloaded until someone asks for it.
(function () {
  var stage = document.getElementById('stage');
  var open = document.getElementById('try');
  var note = document.getElementById('try-note');
  var canvas = document.getElementById('screen');
  var controls = document.getElementById('controls');
  var film = stage.querySelector('video');
  if (!('WebAssembly' in window) || !('DecompressionStream' in window)) return;
  open.hidden = false;

  var program, session, grid;

  function load() {
    if (program) return program;
    program = new Promise(function (resolve, reject) {
      var script = document.createElement('script');
      script.src = 'play/wasm_exec.js';
      script.onload = resolve;
      script.onerror = function () { reject(new Error('wasm_exec.js')); };
      document.head.appendChild(script);
    }).then(function () {
      return fetch('play/boxcrane.wasm.gz');
    }).then(function (response) {
      if (!response.ok) throw new Error('HTTP ' + response.status);
      var plain = response.body.pipeThrough(new DecompressionStream('gzip'));
      return new Response(plain, { headers: { 'Content-Type': 'application/wasm' } }).arrayBuffer();
    }).then(function (bytes) {
      var go = new Go();
      return WebAssembly.instantiate(bytes, go.importObject).then(function (result) {
        return new Promise(function (resolve) {
          addEventListener('boxcrane-ready', resolve, { once: true });
          go.run(result.instance);
        });
      });
    });
    program.catch(function () { program = null; }); // so that trying again can work
    return program;
  }

  // The app draws in whole character cells. Pick how many fit, then how many
  // pixels each gets, without drawing more than the screen can show.
  function measure() {
    var width = stage.clientWidth;
    var columns = Math.max(60, Math.min(150, Math.floor(width / 9)));
    var cellCSS = width / columns;
    var cell = Math.max(7, Math.round(cellCSS * Math.min(devicePixelRatio || 1, 3)));
    while (cell > 7 && cell * columns > 2200) cell--;
    var cellHeight = Math.round(cell * 2.125);
    var tall = width < 700 ? Math.min(innerHeight * 0.72, width * 1.5) : Math.min(innerHeight * 0.86, width * 0.6);
    var rows = Math.max(24, Math.min(52, Math.floor(tall / (cellCSS * 2.125))));
    return { columns: columns, rows: rows, width: cell, height: cellHeight };
  }

  function resize() {
    if (!session) return;
    var next = measure();
    if (grid && ['columns', 'rows', 'width', 'height'].every(function (k) { return grid[k] === next[k]; })) return;
    grid = next;
    session.resize(grid.columns, grid.rows, grid.width, grid.height);
  }

  function start() {
    open.disabled = true;
    open.textContent = 'Loading, 3 MB';
    note.textContent = '';
    load().then(function () {
      var context = canvas.getContext('2d');
      film.pause();
      film.hidden = true;
      open.hidden = true;
      canvas.hidden = false;
      controls.hidden = false;
      session = boxcraneStart({
        frame: function (pixels, width, height) {
          if (canvas.width !== width || canvas.height !== height) {
            canvas.width = width;
            canvas.height = height;
          }
          context.putImageData(new ImageData(pixels, width, height), 0, 0);
        },
        quit: close
      });
      grid = null;
      resize();
      canvas.focus({ preventScroll: true });
    }).catch(function () {
      note.textContent = 'It could not be loaded. Check your connection and try again.';
    }).then(function () {
      open.disabled = false;
      open.textContent = 'Try the dashboard';
    });
  }

  function close() {
    if (session) session.stop();
    session = null;
    canvas.hidden = true;
    controls.hidden = true;
    film.hidden = false;
    open.hidden = false;
    open.focus({ preventScroll: true });
    if (!matchMedia('(prefers-reduced-motion: reduce)').matches) film.play().catch(function () {});
  }

  var names = {
    Enter: 'enter', Escape: 'esc', Backspace: 'backspace', Delete: 'delete', ArrowLeft: 'left', ArrowRight: 'right',
    ArrowUp: 'up', ArrowDown: 'down', Home: 'home', End: 'end', PageUp: 'pgup', PageDown: 'pgdown'
  };

  canvas.addEventListener('keydown', function (event) {
    if (!session || event.metaKey || event.altKey && event.key.length > 1) return;
    var key = names[event.key];
    if (event.key === 'Tab') key = event.shiftKey ? 'shift+tab' : 'tab';
    else if (event.ctrlKey && /^[a-z]$/i.test(event.key)) key = 'ctrl+' + event.key.toLowerCase();
    else if (!key && !event.ctrlKey && Array.from(event.key).length === 1) key = event.key;
    if (!key || key === 'ctrl+c' && String(getSelection())) return;
    event.preventDefault();
    session.key(key);
  });

  function cellAt(event) {
    var box = canvas.getBoundingClientRect();
    return [
      Math.floor((event.clientX - box.left) / box.width * grid.columns),
      Math.floor((event.clientY - box.top) / box.height * grid.rows)
    ];
  }

  canvas.addEventListener('click', function (event) {
    if (!session) return;
    canvas.focus({ preventScroll: true });
    var at = cellAt(event);
    session.click(at[0], at[1]);
  });

  // The wheel belongs to the page until the demo has been clicked into.
  var turned = 0;
  canvas.addEventListener('wheel', function (event) {
    if (!session || document.activeElement !== canvas) return;
    event.preventDefault();
    turned += event.deltaMode ? event.deltaY * 30 : event.deltaY;
    var at = cellAt(event);
    while (Math.abs(turned) >= 30) {
      session.wheel(at[0], at[1], turned > 0);
      turned -= turned > 0 ? 30 : -30;
    }
  }, { passive: false });

  controls.addEventListener('click', function (event) {
    var button = event.target.closest('button');
    if (!button || !session) return;
    if (button.dataset.close !== undefined) return close();
    session.key(button.dataset.key);
    if (matchMedia('(pointer: fine)').matches) canvas.focus({ preventScroll: true });
  });

  open.addEventListener('click', start);
  addEventListener('resize', resize);
})();
