# CI and documentation

Two GitHub Actions workflows live in `.github/workflows/`.

## Tests (`tests.yml`)

Runs on every push to `main`, on every pull request, and by hand
(**Actions → Tests → Run workflow**). A newer push to the same branch
cancels a run in progress.

```mermaid
flowchart LR
    P["push / pull request"] --> U["Unit tests<br/>Python 3.10 – 3.15"]
    P --> I["Integration tests<br/>Python 3.12 + Postgres"]
```

**Unit tests** run on Python 3.10, 3.11, 3.12, 3.13, 3.14 and 3.15, with the
provider extras the tests use (`TEST_EXTRAS`). One version failing does not
stop the others.

!!! note "Python 3.15 is a preview"
    `onnxruntime` (needed by the `fastembed` extra) has no wheels for
    Python 3.15 yet, so the 3.15 job installs without `fastembed` and skips
    its tests. The job may fail without failing the workflow
    (`continue-on-error`).

**Integration tests** run every test on Python 3.12 against a
`pgvector/pgvector:0.8.7-pg18` service container (the image the compose
file uses), with the embedded vector DB extras (Chroma, LanceDB, FAISS,
Milvus Lite) so the vector DB tests run on every backend. The database is
`pagelore_test`, given to the tests with `PAGELORE_TEST_DATABASE_URL`
([Tests](tests.md)).

Dependencies install from `uv.lock` (`uv sync --frozen`), and uv's cache is
kept between runs.

## Docs (`docs.yml`)

Builds this site with MkDocs Material and publishes it to GitHub Pages:

| Event | What happens |
|---|---|
| Push to `main` that changes `docs/`, `mkdocs.yml` or the workflow | Build, then deploy |
| Pull request that changes them | Build only, to catch broken links |
| Run by hand (**Actions → Docs → Run workflow**) | Build, then deploy |

The build runs `mkdocs build --strict`, which fails on a broken link or
anchor. MkDocs Material is installed from `docs/requirements.txt` into a
throwaway environment (`uv run --no-project`), so it never enters the app's
dependencies or `uv.lock`.

The site is published at
<https://saqrianoo.github.io/Pagelore/>.

### Turning on GitHub Pages

Once, in the repository on GitHub:

1. Open **Settings → Pages**.
2. Under **Build and deployment → Source**, choose **GitHub Actions**.
3. Run the Docs workflow (push a docs change to `main`, or run it by hand).

The deploy job uses the `github-pages` environment, which GitHub creates on
the first deployment. By default it only accepts deployments from `main`.

### Editing a page

Each page has an edit button (:material-file-edit-outline:) that opens its
Markdown file on GitHub. To work locally, see
[Preview the documentation](index.md#preview-the-documentation).

Pages are added to the navigation in the `nav:` section of `mkdocs.yml`.
