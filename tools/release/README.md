# openpilot releases

```
## release checklist

### Go to staging
- [ ] make a GitHub issue to track release with this checklist
- [ ] create release master branch
  - [ ] create a branch from upstream master named `zerotentwo` for release `v0.10.2`
  - [ ] revert risky commits (double check with autonomy team)
  - [ ] push the new branch
- [ ] push to staging:
  - [ ] make sure you are on the newly created release master branch (`zerotentwo`)
  - [ ] run `BRANCH=devel-staging tools/release/build_stripped.sh`. Jenkins will then automatically build staging on device, run `test_onroad` and update the staging branch
- [ ] bump version on master: `openpilot/common/version.h` and `RELEASES.md`
- [ ] post on Discord, tag `@release crew`

### Go to release
- [ ] before going to release, test the following:
  - [ ] update from previous release -> new release
  - [ ] update from new release -> previous release
  - [ ] fresh install with `openpilot-test.comma.ai`
  - [ ] drive on fresh install
  - [ ] no submodules or LFS
  - [ ] check MTBF, etc.
  - [ ] stress test passes in production
- [ ] publish the blog post
- [ ] `git reset --hard origin/release-mici-staging`
- [ ] tag the release: `git tag v0.X.X <commit-hash> && git push origin v0.X.X`
- [ ] create GitHub release
- [ ] final test install on `openpilot.comma.ai`
- [ ] update factory provisioning
- [ ] close out milestone and issue
- [ ] post on Discord, X, etc.
```

## Publishing a release

`publish_release.py` prepares release metadata and can publish a release through `gh` or `glab`.

Preview the release target, version, notes, provider, and assets without writing files:

```bash
python3 tools/release/publish_release.py --target test
```

Write the notes, manifest, checksums, and an optional source archive:

```bash
python3 tools/release/publish_release.py --target test --bundle --asset path/to/prebuilt-artifact.tar.gz --prepare
```

Publish to the GitLab remote:

```bash
glab auth login --hostname jihulab.com
python3 tools/release/publish_release.py --target test --remote origin --asset path/to/prebuilt-artifact.tar.gz --publish
```

Publish to GitHub instead:

```bash
gh auth login
python3 tools/release/publish_release.py --target test --remote github --provider github --asset path/to/prebuilt-artifact.tar.gz --publish
```

The script reads the version from `openpilot/sunnypilot/common/version.h` at the
selected commit and uses the first `CHANGELOG.md` section for release notes. It
does not bump the source version automatically. Generated files are written to
`dist/release/<tag>/` by default:

- `release-notes.md`
- `release-manifest.json`
- `SHA256SUMS.txt`
- `openpilot-<tag>.tar.gz` when `--bundle` is used

Publishing creates and pushes the Git tag before creating the release. Use
`--prepare` instead of `--publish` to inspect everything first. `--draft`,
`--prerelease`, and `--latest` are GitHub-only options.
