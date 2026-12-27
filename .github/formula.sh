#!/usr/bin/env bash
# Prints the Homebrew formula for a release: formula.sh VERSION SHA256
set -euo pipefail
version="${1:-}" sha256="${2:-}"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "formula: '$version' is not MAJOR.MINOR.PATCH" >&2; exit 1; }
[[ "$sha256" =~ ^[a-f0-9]{64}$ ]] || { echo "formula: '$sha256' is not a sha256" >&2; exit 1; }
cat <<RUBY
class Boxcrane < Formula
  desc "Linux VMs and terminal app for Apple containers on Apple silicon"
  homepage "https://pzep1.github.io/boxcrane"
  url "https://github.com/pzep1/boxcrane/releases/download/v${version}/boxcrane-darwin-arm64.tar.gz"
  sha256 "${sha256}"
  license "MIT"

  depends_on arch: :arm64
  depends_on :macos
  depends_on "zstd"

  def install
    libexec.install "boxcrane", "bx", "boxcrane-vm", "ramdisk", "ubuntu-start", "skills"
    bin.install_symlink libexec/"boxcrane"
    bin.install_symlink libexec/"bx"
  end

  def caveats
    <<~EOS
      Initialize Ubuntu workspaces, ~/.ssh/config.d/boxcrane (Host bx-*), and agent skills:
        bx init
        bx start dev
        bx shell dev

      For the optional Apple container dashboard:
        brew install container && container system start

      To try the dashboard demo without Apple's container CLI:
        boxcrane --demo
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/boxcrane --version")
    assert_match "boxcrane for agents", shell_output("#{bin}/boxcrane guide")
    assert_match "start NAME", shell_output("#{bin}/boxcrane machine --help")
    assert_match "init [OPTIONS]", shell_output("#{bin}/bx --help")
  end
end
RUBY
