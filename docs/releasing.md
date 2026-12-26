# Releasing

```sh
git tag v0.7.0 && git push origin v0.7.0
```

The release workflow then:

1. checks the tag and its access to the Homebrew tap, before changing anything,
2. runs the tests, builds the Apple silicon binary, and runs it on a Mac,
3. publishes a GitHub release with the archive and its checksum,
4. points the formula in [pzep1/homebrew-tap](https://github.com/pzep1/homebrew-tap) at that archive.

Every step can run again safely.

The tap is a separate repository. The workflow writes to it with a deploy key, stored here as the secret `HOMEBREW_TAP_DEPLOY_KEY`. To replace it, make a key with `ssh-keygen`, add the public half to the tap with `gh repo deploy-key add --allow-write`, and store the private half with `gh secret set`.

`.github/formula.sh VERSION SHA256` prints the formula. Edit the formula there, not in the tap.

The website is `docs/index.html`, published by GitHub Pages from `main`.

The pictures and the video come from the demo fleet. After changing how something looks, run `go run ./tools/media`.
