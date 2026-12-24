# Building and publishing releases

Push a stable semantic version tag from a release commit.

```bash
git tag -a v0.1.0 -m "Virtbyte v0.1.0"
git push origin v0.1.0
```

The version is taken from the tag. Python workspace metadata is stamped in the
disposable CI checkout, and native package names and Helm chart metadata use the
same version.

## Build outputs

| Artifact | Destination |
| --- | --- |
| Control plane and agent DEB/RPM (amd64) | GitHub Releases |
| Python wheels and source distributions | GitHub Releases |
| Static frontend archive | GitHub Releases |
| Versioned Helm chart | GitHub Releases |
| Terraform client entrypoint (Linux amd64) | GitHub Releases |
| SHA256SUMS and container image list | GitHub Releases |
| Backend, frontend, agent and local runtime images | GitHub Container Registry |

The container names are derived from the lowercase GitHub repository name.
The packaged Helm chart refers to those images. Native packages expect
`/usr/bin/python3.14` on the target host. The Terraform entrypoint is the existing
API client scaffold.

## Publication requirements

The publish job runs after every CI check and release build succeeds, including
the existing 97% Python coverage threshold. A failed gate leaves build artifacts
available in the Actions run. The job uses GitHub's built-in token with
`contents: write` and `packages: write` permissions. Repository and organization
policies must allow these operations.

The workflow creates a draft release, pushes the tested images, uploads files
and checksums, and publishes the draft. A retry can resume an unfinished draft.
An already published release is skipped. Container package visibility is managed
in GitHub Packages.

Verify downloaded files using `sha256sum -c SHA256SUMS` from the directory
containing the release assets.

## Project site

The GitHub Pages workflow publishes the project site from `site/` on changes to
`main` that affect the site or its shared branding. In the repository's **Settings →
Pages**, select **GitHub Actions** as the source, then run the **GitHub Pages** workflow.
The deployment URL appears in the workflow run.

Preview the staged site locally.

```bash
bash tools/build_pages.sh
python3 -m http.server 8081 --bind 127.0.0.1 --directory dist/pages
```

Open <http://127.0.0.1:8081/>.
