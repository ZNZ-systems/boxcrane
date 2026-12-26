# Releasing

```sh
git tag v0.7.0 && git push origin v0.7.0
```

The release workflow then:

1. checks the tag and its access to the Homebrew tap, before changing anything,
2. runs the tests, and builds and checks the Apple silicon binary,
3. publishes a GitHub release with the archive and its checksum,
4. points the formula in [pzep1/homebrew-tap](https://github.com/pzep1/homebrew-tap) at that archive,
5. adds `boxcrane.mcpb` to the release and lists it in the [MCP registry](https://registry.modelcontextprotocol.io) as `io.github.pzep1/boxcrane`.

Every step can run again safely. If a run failed because of the workflow itself, fix the workflow on `main` and start it by hand for the same tag: `gh workflow run release.yml -f tag=v0.6.0`.

It runs on Linux, so try the result on a Mac afterwards: `brew install pzep1/tap/boxcrane && boxcrane --demo`.

The tap is a separate repository. The workflow writes to it with a deploy key, stored here as the secret `HOMEBREW_TAP_DEPLOY_KEY`. To replace it, make a key with `ssh-keygen`, add the public half to the tap with `gh repo deploy-key add --allow-write`, and store the private half with `gh secret set`.

`.github/formula.sh VERSION SHA256` prints the formula. Edit the formula there, not in the tap.

The website is `docs/index.html`. Every push to `main` publishes it, with the demo built from the current code by `web/build.sh`. The guides in `docs/` become pages of it with `go run -C tools/site .`, which also writes the sitemap. To see it all locally, run both and then `python3 -m http.server -d docs`.

Keep `docs/google572e538be148dd23.html` and the `.txt` file with a 32 character name. They show Google and IndexNow that the website is ours.

The pictures and the video come from the demo fleet. After changing how something looks, run `go run ./tools/media`.

## MCP registry

The registry is where MCP clients and directories look for servers. An entry cannot be changed once a version is listed, only followed by a newer version. `.github/mcp.sh` makes the bundle and the entry, and `gh workflow run mcp.yml -f tag=v0.7.0` lists a release that is not there yet. GitHub proves who is publishing, so there is no key to look after.
