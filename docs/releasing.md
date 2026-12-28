# Releasing

```sh
git tag v0.8.0 && git push origin v0.8.0
```

The release workflow (`.depot/workflows/release.yml`) runs on Apple silicon with macOS 15 and:

1. checks the tag and its access to the Homebrew tap, before changing anything,
2. runs `blood check && blood test` and builds the release `boxcrane` CLI (with `bx` as a second name of the same file), signed `boxcrane-vm` host and its `libboxcrane.dylib`, arm64 Linux `ramdisk`, and bundled agent skills,
3. publishes a GitHub release with the archive and its checksum,
4. points the formula in [pzep1/homebrew-tap](https://github.com/pzep1/homebrew-tap) at that archive.

The published release then starts the workflow *MCP registry* on GitHub, which adds `boxcrane.mcpb` to it and lists it in the [MCP registry](https://registry.modelcontextprotocol.io) as `io.github.ZNZ-systems/boxcrane`.

CI and releases run on [Depot CI](https://depot.dev), paid by the organization ZNZ. The workflows are in `.depot/workflows`. `main` requires the check `CI / test`. Two workflows stay on GitHub Actions, on Linux: the website (GitHub Pages) and the MCP registry, where GitHub proves who is publishing.

To attach the prebuilt 16 KB Linux kernel and Ubuntu 24.04 ARM64 base image for zero-build `bx init`, package them on an Apple silicon Mac and upload to the release:

```sh
engine/release-images.sh dist/images
gh release upload v0.8.0 dist/images/kernel dist/images/ubuntu.img.zst dist/images/SHA256SUMS --clobber
```

Every step can run again safely. If a run failed because of the workflow itself, fix the workflow on `main` and start it by hand for the same tag: `depot ci dispatch --repo ZNZ-systems/boxcrane --workflow release.yml --ref main --input tag=v0.8.0`.

Try the result on an Apple silicon Mac afterwards: `brew install pzep1/tap/boxcrane && bx init && bx start dev`.

The tap is a separate repository. The workflow writes to it with a deploy key, stored in Depot as the secret `HOMEBREW_TAP_DEPLOY_KEY`. To replace it, make a key with `ssh-keygen`, add the public half to the tap with `gh repo deploy-key add --allow-write`, and store the private half with `depot ci secrets set HOMEBREW_TAP_DEPLOY_KEY --repo ZNZ-systems/boxcrane --from-stdin`.

`.github/formula.sh VERSION SHA256` prints the formula. Edit the formula there, not in the tap.

The website is `docs/index.html`. Every push to `main` publishes it. The guides in `docs/` become pages of it with `(cd tools/site && blood pkg fetch && blood run)`, which also writes the sitemap and checks local links. To preview locally, run that command and then `python3 -m http.server -d docs`.

Keep `docs/google572e538be148dd23.html` and the `.txt` file with a 32 character name. They show Google and IndexNow that the website is ours.

## MCP registry

The registry is where MCP clients and directories look for servers. An entry cannot be changed once a version is listed, only followed by a newer version. `.github/mcp.sh` makes the bundle and the entry, and `gh workflow run mcp.yml -f tag=v0.8.0` lists a release that is not there yet. GitHub proves who is publishing, so there is no key to look after.
