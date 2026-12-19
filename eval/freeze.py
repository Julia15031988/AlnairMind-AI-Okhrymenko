"""Freeze a dataset version: write its manifest.

    python -m eval.freeze v1

Refuses to overwrite an existing manifest: a published version is immutable, and
any change to the corpus, queries or pipeline belongs in a new version.
"""

import sys
from collections.abc import Sequence

from eval.dataset import MANIFEST_NAME, canonical_json, compute_manifest, dataset_dir
from eval.setup import current_pipeline


def main(argv: Sequence[str]) -> int:
    if len(argv) != 1:
        print("usage: python -m eval.freeze <version>")
        return 2
    directory = dataset_dir(argv[0])
    manifest = compute_manifest(directory, current_pipeline())
    with (directory / MANIFEST_NAME).open(
        "x", encoding="utf-8", newline="\n"
    ) as handle:
        handle.write(canonical_json(manifest))
    print(f"Frozen {argv[0]}: {manifest['dataset_sha256']}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
