#!/usr/bin/env bash
# Prints the Homebrew formula for a release: formula.sh VERSION SHA256
set -euo pipefail
version="${1:-}" sha256="${2:-}"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "formula: '$version' is not MAJOR.MINOR.PATCH" >&2; exit 1; }
[[ "$sha256" =~ ^[a-f0-9]{64}$ ]] || { echo "formula: '$sha256' is not a sha256" >&2; exit 1; }
cat <<RUBY
class Lazycontainer < Formula
  desc "Terminal app for Apple containers, with Compose and sandboxes for agents"
  homepage "https://github.com/pzep1/lazycontainer"
  url "https://github.com/pzep1/lazycontainer/releases/download/v${version}/lazycontainer-darwin-arm64.tar.gz"
  sha256 "${sha256}"
  license "GPL-3.0-or-later"

  head do
    url "https://github.com/pzep1/lazycontainer.git", branch: "main"
    depends_on "go" => :build
  end

  depends_on arch: :arm64
  depends_on "container"
  depends_on :macos

  conflicts_with "lazycontainer", because: "both install a \`lazycontainer\` binary"

  def install
    if build.head?
      system "go", "build", *std_go_args(ldflags: "-s -w -X main.version=HEAD"), "./cmd/lazycontainer"
    else
      bin.install "lazycontainer"
    end
  end

  def caveats
    <<~EOS
      Start Apple's container services once before the first use:
        container system start

      To look around without them:
        lazycontainer --demo
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/lazycontainer --version")
    system bin/"lazycontainer", "yard", "--demo", "--shot", testpath/"yard.png"
    assert_path_exists testpath/"yard.png"
  end
end
RUBY
