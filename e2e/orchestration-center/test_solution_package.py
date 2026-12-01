"""The 26-winter solution-package FIT case for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. The chain under test
is the imported-solution-package management API (list / detail / delete) over
the bundled seed set. The disposable fixture is a copy of one bundled package
record placed directly in the center's solution-package directory
(``OC_SOLUTION_PACKAGES_DIR``) and removed by the case; the 19 bundled seeds
are asserted against the pre-case baseline and left untouched. The final step
of the case is cleanup.
"""

import json
from pathlib import Path

import pytest

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
]

DISPOSABLE_FILENAME = "it-delete-001"
BUNDLED_SEED_COUNT = 19  # samples/solution_packages seed set (file mode, TESTING unset)


def _envelope_data(res, label):
    assert res.status == 200, f"{label}: HTTP {res.status}: {res.body[:300]}"
    body = res.json or {}
    assert body.get("status") == "success", f"{label}: unexpected envelope: {res.body[:300]}"
    return body.get("data")


@getattr(pytest.mark, "FIT-orchestration-center-solution-package-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P2
@pytest.mark.full
def test_solution_package_001_list_read_delete(oc_client, oc_env, cleanup):
    """FIT-orchestration-center-solution-package-001: List, read and delete bundled solution packages."""
    if not oc_env.solution_packages_dir:
        pytest.skip(
            "OC_SOLUTION_PACKAGES_DIR is not set (the case needs filesystem access "
            "to the center's solution-packages directory; remote/K8s-only hosts "
            "cannot place the disposable fixture)")
    package_dir = Path(oc_env.solution_packages_dir)
    fixture_path = package_dir / f"{Path(DISPOSABLE_FILENAME).stem}.json"
    cleanup.add("remove disposable fixture file", _remove_fixture_file, fixture_path)

    # Precondition: the baseline (the bundled seeds) before any mutation.
    baseline = _package_list(oc_client, "baseline list")
    baseline_names = [entry.get("pdf_filename") for entry in baseline]
    assert all(isinstance(name, str) and name for name in baseline_names), \
        f"baseline entries carry no pdf_filename: {baseline[:2]!r:.200}"
    if len(baseline) != BUNDLED_SEED_COUNT:
        # Anchored mode: the exact 19/20 counts hold only on a seeded data root.
        print(f"[solution-package-001] baseline is {len(baseline)} entries, "
              f"not the seeded {BUNDLED_SEED_COUNT} (shared data root)")

    # Step 2: detail of one bundled package renders the management view.
    bundled = next(entry for entry in baseline if entry.get("pdf_filename") != DISPOSABLE_FILENAME)
    detail = _envelope_data(
        oc_client.get_solution_package(bundled["pdf_filename"]), "bundled detail")
    assert isinstance(detail, dict), f"bundled detail is not an object: {detail!r:.200}"
    chapters = detail.get("chapters")
    assert isinstance(chapters, dict) and chapters, f"bundled detail has no chapters: {detail!r:.200}"
    titles = detail.get("chapter_titles")
    assert isinstance(titles, list) and len(titles) == detail.get("chapter_count"), \
        f"chapter_titles {titles!r:.100} does not match chapter_count {detail.get('chapter_count')!r}"

    # Precondition: place the disposable package (a copy with a unique filename).
    fixture = dict(detail)
    fixture["pdf_filename"] = DISPOSABLE_FILENAME
    package_dir.mkdir(parents=True, exist_ok=True)
    fixture_path.write_text(json.dumps(fixture, ensure_ascii=False), encoding="utf-8")

    # Step 1: the list includes the disposable package with the baseline intact.
    listed = _package_list(oc_client, "list with fixture")
    listed_names = [entry.get("pdf_filename") for entry in listed]
    assert DISPOSABLE_FILENAME in listed_names, "the disposable package is not listed"
    assert set(baseline_names) <= set(listed_names), "a baseline package disappeared from the list"
    assert len(listed) == len(baseline) + 1, \
        f"list grew by {len(listed) - len(baseline)} entries, expected exactly 1"

    # Step 3: the disposable package detail returns the copied chapter structure.
    disposable = _envelope_data(
        oc_client.get_solution_package(DISPOSABLE_FILENAME), "disposable detail")
    assert disposable.get("pdf_filename") == DISPOSABLE_FILENAME
    assert disposable.get("chapters") == chapters, "copied chapter structure changed"
    assert disposable.get("chapter_count") == detail.get("chapter_count")

    # Step 4: delete once (200, gone from the list), then again (404 envelope).
    res = oc_client.delete_solution_package(DISPOSABLE_FILENAME)
    assert res.status == 200, f"first delete: HTTP {res.status}: {res.body[:300]}"
    after_delete = _package_list(oc_client, "list after delete")
    assert DISPOSABLE_FILENAME not in [
        entry.get("pdf_filename") for entry in after_delete], \
        "the disposable package is still listed after DELETE"
    res = oc_client.delete_solution_package(DISPOSABLE_FILENAME)
    assert res.status == 404, f"second delete: HTTP {res.status}: {res.body[:300]}"
    body = res.json or {}
    assert body.get("status") == "error" and body.get("data") is None, \
        f"second delete is not an error envelope: {res.body[:300]}"

    # Step 5: the seed set is untouched (the baseline survives; no fixture file).
    final = _package_list(oc_client, "final list")
    final_names = [entry.get("pdf_filename") for entry in final]
    assert final_names == baseline_names, "the final list differs from the baseline"
    assert not fixture_path.exists(), "the disposable fixture file is still on disk"
    if len(baseline) == BUNDLED_SEED_COUNT:
        assert len(final) == BUNDLED_SEED_COUNT, "the bundled seed count changed"


def _package_list(oc_client, label):
    data = _envelope_data(oc_client.list_solution_packages(), label)
    assert isinstance(data, list), f"{label}: data is not a list: {str(data)[:200]}"
    return data


def _remove_fixture_file(path: Path):
    try:
        path.unlink()
    except FileNotFoundError:
        pass
