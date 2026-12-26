# Shared by build.sh and setup.sh. Never unpack a partial or unverified download.
fetch() {
  local file="$out/cache/$1" url="$2" digest="$3"
  mkdir -p "$out/cache"
  if [[ ! -f "$file" ]] || [[ "$(shasum -a 256 < "$file" | cut -d' ' -f1)" != "$digest" ]]; then
    echo "Downloading $1"
    curl --silent --fail --show-error --location --retry 3 --proto '=https' --proto-redir '=https' "$url" -o "$stage/download"
    [[ "$(shasum -a 256 < "$stage/download" | cut -d' ' -f1)" == "$digest" ]] || { echo "Checksum mismatch for $1" >&2; exit 1; }
    mv "$stage/download" "$file"
  fi
}
