#!/usr/bin/env bash
# Prints the Homebrew formula for a release: formula.sh VERSION SHA256
set -euo pipefail
version="${1:-}" sha256="${2:-}"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "formula: '$version' is not MAJOR.MINOR.PATCH" >&2; exit 1; }
[[ "$sha256" =~ ^[a-f0-9]{64}$ ]] || { echo "formula: '$sha256' is not a sha256" >&2; exit 1; }
cat <<RUBY
class Boxcrane < Formula
  desc "Terminal app for Apple containers, with Compose and sandboxes for agents"
  homepage "https://pzep1.github.io/boxcrane"
  url "https://github.com/pzep1/boxcrane/releases/download/v${version}/boxcrane-darwin-arm64.tar.gz"
  sha256 "${sha256}"
  license "MIT"

  head do
    url "https://github.com/pzep1/boxcrane.git", branch: "main"
    depends_on "go" => :build
  end

  depends_on arch: :arm64
  depends_on "container"
  depends_on :macos

  def install
    if build.head?
      system "go", "build", *std_go_args(ldflags: "-s -w -X main.version=HEAD"), "./cmd/boxcrane"
    else
      bin.install "boxcrane"
    end
  end

  def caveats
    <<~EOS
      Start Apple's container services once before the first use:
        container system start

      To look around without them:
        boxcrane --demo
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/boxcrane --version")
    system bin/"boxcrane", "yard", "--demo", "--shot", testpath/"yard.png"
    assert_path_exists testpath/"yard.png"
  end
end
RUBY
