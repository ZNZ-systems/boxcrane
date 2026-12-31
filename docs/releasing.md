# Releasing

`bx init` downloads the Linux kernel, the Ubuntu image and the Alpine image of `boxcrane vm` from the release with its own version. So a release without them breaks every new install. The first start with `--gpu` does the same with the GPU pack. Begin with a draft that has them, because nobody sees a draft:

```sh
gh release create v0.9.2 --draft --title v0.9.2 --notes-file notes.md
cd dist/images    # see below
gh release upload v0.9.2 kernel ubuntu.img.zst alpine.img.zst boxcrane-gpu-darwin-arm64.tar.gz SHA256SUMS
```

If this prints nothing, the engine is that of the last release. Then take the kernel and the two images from there with `gh release download` (v0.9.1 and older have no `alpine.img.zst`). The GPU pack has to be made again, because it only fits the version that is in it:

```sh
git diff --stat v0.9.1 -- engine ':!engine/install-skills*'
```

Otherwise make them on an Apple silicon Mac with `engine/agents.sh && engine/release-images.sh`, which puts them in `dist/images`. Raise the version in `src/version.blood` before that, and have Xcode there: `release-images.sh` also makes the GPU pack.

Test on a real Mac, see [CONTRIBUTING.md](../CONTRIBUTING.md). Then merge the pull request that raises the version, and build:

```sh
git tag v0.9.2 && git push origin v0.9.2
```

When the workflow has added the archive to the draft, publish it and run the workflow again. Only then it changes the Homebrew tap, because a draft does not count as the latest release:

```sh
gh release edit v0.9.2 --draft=false --latest
depot ci dispatch --repo ZNZ-systems/boxcrane --workflow release.yml --ref main --input tag=v0.9.2
```

The release workflow (`.depot/workflows/release.yml`) runs on Apple silicon with macOS 15 and:

1. checks the tag and its access to the Homebrew tap, before changing anything,
2. runs `blood check && blood test` and builds the release `boxcrane` CLI (with `bx` as a second name of the same file), signed `boxcrane-vm` host and its `libboxcrane.dylib`, arm64 Linux `ramdisk`, and bundled agent skills,
3. adds the archive and its checksum to the GitHub release, and makes a public one if there is none,
4. points the formula in [pzep1/homebrew-tap](https://github.com/pzep1/homebrew-tap) at that archive, if this is the latest release and has the kernel, both images and the GPU pack.

The published release then starts the workflow *MCP registry* on GitHub, which adds `boxcrane.mcpb` to it and lists it in the [MCP registry](https://registry.modelcontextprotocol.io) as `io.github.ZNZ-systems/boxcrane`.

CI and releases run on [Depot CI](https://depot.dev), paid by the organization ZNZ. The workflows are in `.depot/workflows`. `main` requires the check `CI / test`. Two workflows stay on GitHub Actions, on Linux: the website (GitHub Pages) and the MCP registry, where GitHub proves who is publishing.

Every step can run again safely. If a run failed because of the workflow itself, fix the workflow on `main` and start it by hand for the same tag: `depot ci dispatch --repo ZNZ-systems/boxcrane --workflow release.yml --ref main --input tag=v0.9.2`.

Try the result on an Apple silicon Mac afterwards: `brew install pzep1/tap/boxcrane && bx init && boxcrane vm -- uname -a && bx start dev`.

The tap is a separate repository. The workflow writes to it with a deploy key, stored in Depot as the secret `HOMEBREW_TAP_DEPLOY_KEY`. To replace it, make a key with `ssh-keygen`, add the public half to the tap with `gh repo deploy-key add --allow-write`, and store the private half with `depot ci secrets set HOMEBREW_TAP_DEPLOY_KEY --repo ZNZ-systems/boxcrane --from-stdin`.

`.github/formula.sh VERSION SHA256` prints the formula. Edit the formula there, not in the tap.

The website is `docs/index.html`. Every push to `main` publishes it. The guides in `docs/` become pages of it with `(cd tools/site && blood pkg fetch && blood run)`, which also writes the sitemap and checks local links. To preview locally, run that command and then `python3 -m http.server -d docs`.

Keep `docs/google572e538be148dd23.html` and the `.txt` file with a 32 character name. They show Google and IndexNow that the website is ours.

## MCP registry

The registry is where MCP clients and directories look for servers. An entry cannot be changed once a version is listed, only followed by a newer version. `.github/mcp.sh` makes the bundle and the entry, and `gh workflow run mcp.yml -f tag=v0.9.2` lists a release that is not there yet. GitHub proves who is publishing, so there is no key to look after.
