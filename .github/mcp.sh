#!/usr/bin/env bash
# Makes what the MCP registry needs from a published binary:
#   mcp.sh bundle VERSION BINARY OUTPUT_DIR   boxcrane.mcpb, which MCP clients install
#   mcp.sh server VERSION BUNDLE              server.json, the registry's entry
set -euo pipefail
repo="https://github.com/ZNZ-systems/boxcrane"
site="https://znz-systems.github.io/boxcrane"
summary="Native Linux VMs and workspaces on Apple silicon, written in Blood."

case "$1" in
bundle)
  version="$2" binary="$3" out="$4"
  stage="$(mktemp -d)"
  trap 'rm -rf "$stage"' EXIT
  mkdir -p "$out" "$stage/server"
  install -m 755 "$binary" "$stage/server/boxcrane"
  cp LICENSE "$stage/"
  cp docs/media/icon.png "$stage/icon.png"
  jq -n --arg version "$version" --arg summary "$summary" --arg repo "$repo" --arg site "$site" '{
    manifest_version: "0.3",
    name: "boxcrane",
    display_name: "boxcrane",
    version: $version,
    description: $summary,
    long_description: "Run code in native Linux VMs directly on Apple Virtualization.framework (zero external container CLI). Supports persistent Ubuntu workspaces, shared-VM agent sandboxes, and live Linux telemetry on Apple silicon.",
    author: { name: "pzep1", url: "https://github.com/pzep1" },
    repository: { type: "git", url: ($repo + ".git") },
    homepage: $site,
    documentation: ($site + "/agents/"),
    support: ($repo + "/issues"),
    icon: "icon.png",
    license: "MIT",
    keywords: ["sandbox", "macos", "linux-vm", "apple-silicon", "boxcrane"],
    tools_generated: true,
    compatibility: { platforms: ["darwin"] },
    server: {
      type: "binary",
      entry_point: "server/boxcrane",
      mcp_config: {
        command: "${__dirname}/server/boxcrane",
        args: ["mcp"],
        env: { PATH: "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin" }
      }
    }
  }' > "$stage/manifest.json"
  target="$(cd "$out" && pwd)/boxcrane.mcpb"
  rm -f "$target"
  (cd "$stage" && zip -q -X -r "$target" manifest.json icon.png LICENSE server)
  ;;
server)
  version="$2" bundle="$3"
  sha256="$(shasum -a 256 "$bundle" | cut -d' ' -f1)"
  jq -n --arg version "$version" --arg summary "$summary" --arg repo "$repo" --arg site "$site" --arg sha256 "$sha256" '{
    "$schema": "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json",
    name: "io.github.ZNZ-systems/boxcrane",
    title: "boxcrane",
    description: $summary,
    version: $version,
    websiteUrl: $site,
    repository: { url: $repo, source: "github" },
    icons: [{ src: ($site + "/media/icon.png"), mimeType: "image/png", sizes: ["512x512"] }],
    packages: [{
      registryType: "mcpb",
      identifier: ($repo + "/releases/download/v" + $version + "/boxcrane.mcpb"),
      fileSha256: $sha256,
      transport: { type: "stdio" }
    }]
  }'
  ;;
*)
  echo "usage: mcp.sh bundle VERSION BINARY OUTPUT_DIR | server VERSION BUNDLE" >&2
  exit 1
  ;;
esac
