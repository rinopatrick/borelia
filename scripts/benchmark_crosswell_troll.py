#!/usr/bin/env python
"""Frozen opt-in cross-well GR-shape projection benchmark: Troll West 31/2-7 <-> 31/2-9."""

import argparse
import bisect
import hashlib
import json
import math
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORCE_COMMIT = "c8d01ee92c1c8e1ecba36f96cca6ea7b689338a1"
METHOD = "gr_shape_tvdss_v1"
FROZEN_HASHES = {
    ROOT / "backend/crosswell_top_projection.py": (
        "068ea20da9f2df4aa4704390011d94255c4d2a58b130ee15d0b0788c0fe0f48e"
    ),
    ROOT / "backend/routers/correlation.py": (
        "b5395cc3923125b8be126dc9976354fb4e741cf98064ddb9f341d924c1b92e9d"
    ),
}
LAS_SLICE_MD_M = (1230.0, 1655.0)
TARGET_SEARCH_TVDSS_M = (1235.0, 1620.0)
TOLERANCE_TVDSS_M = 1.5
MAX_DATUM_ANCHOR_DIFF_M = 0.05
DATUM_MIN_MD_M = 1100.0
MAX_BRACKET_GAP_M = 0.2
NULL = -999.25
VERTICAL_DATUM_ID = "MSL_SODIR_SHELL_TABLE_4_4_VERIFIED"
MAX_SURVEY_STATIONS = 4096
CORRELATION_PREVIEW_PATH = "/api/correlation/project-tops-preview"

WELLS = {
    "31_2-7": {
        "key": "31_2-7",
        "label": "Troll West 31/2-7 (Sodir 70)",
        "las_name": "31_2-7.las",
        "npdid": 70,
        "size": 2258434,
        "sha256": "70f16a59e06b9535ca1dea4344d16fc321b6bfa610d57ff22d08c3e15ea347a4",
        "git_blob": "ce8c581bb02531119cfdf4100968d2e245ebbbb0",
        "url": (
            f"https://github.com/bolgebrygg/Force-2020-Machine-Learning-competition/blob/{FORCE_COMMIT}"
            "/lithology_competition/data/las_files_Lithostrat_data/31_2-7.las"
        ),
        "sodir_url": "https://factpages.sodir.no/en/wellbore/PageView/With/WellLogs/70",
        "completion_report_url": (
            "https://factpages.sodir.no/pbl/wellbore_documents/70_01_31_2_7_Completion_Report_and_Completion_log.pdf#page=39"
        ),
        "kb_m": 25.0,
        "table_4_4_survey": [
            (420.0, 0.5, 338.0),
            (455.0, 1.0, 299.0),
            (569.0, 0.25, 64.0),
            (670.0, 0.25, 34.0),
            (823.0, 0.75, 254.0),
            (919.0, 0.0, 0.0),
            (1019.0, 0.0, 0.0),
            (1114.0, 0.0, 0.0),
            (1248.0, 1.0, 340.0),
            (1373.0, 1.0, 337.0),
            (1517.0, 0.0, 0.0),
            (1660.0, 0.75, 304.0),
        ],
        "reference_tops_md_rkb_m": [
            ("BALDER FM", 1304.0),
            ("SELE FM", 1366.0),
            ("LISTA FM", 1406.0),
            ("VÅLE FM", 1524.0),
            ("CROMER KNOLL GP", 1531.0),
            ("DRAUPNE FM", 1535.0),
            ("SOGNEFJORD FM", 1546.0),
            ("HEATHER FM", 1601.0),
        ],
        "survey_id": "31_2-7_zloc_verified_table_4_4",
    },
    "31_2-9": {
        "key": "31_2-9",
        "label": "Troll West 31/2-9 (Sodir 88)",
        "las_name": "31_2-9.las",
        "npdid": 88,
        "size": 2455489,
        "sha256": "02eda57791f52ddee968fb5cdb87d08299c0e17f22558bd4ad8e5483d9b352d9",
        "git_blob": "69e33304d38c71699fb54ea3125ef476a4ce46a2",
        "url": (
            f"https://github.com/bolgebrygg/Force-2020-Machine-Learning-competition/blob/{FORCE_COMMIT}"
            "/lithology_competition/data/las_files_Lithostrat_data/31_2-9.las"
        ),
        "sodir_url": "https://factpages.sodir.no/en/wellbore/PageView/With/WellLogs/88",
        "completion_report_url": (
            "https://factpages.sodir.no/pbl/wellbore_documents/88_01_31_2_9_Completion_Report_and_Completion_log.pdf#page=33"
        ),
        "kb_m": 25.0,
        "table_4_4_survey": [
            (404.0, 1.0, 0.0),
            (433.0, 0.5, 0.0),
            (460.0, 0.25, 0.0),
            (605.0, 0.5, 0.0),
            (701.0, 0.5, 0.0),
            (816.0, 0.25, 0.0),
            (890.0, 0.0, 0.0),
            (1108.0, 0.25, 312.0),
            (1356.0, 1.5, 49.0),
            (1500.0, 1.75, 78.0),
            (1543.0, 2.0, 74.0),
            (1730.0, 2.25, 79.0),
        ],
        "reference_tops_md_rkb_m": [
            ("BALDER FM", 1292.0),
            ("SELE FM", 1356.0),
            ("LISTA FM", 1402.0),
            ("VÅLE FM", 1526.0),
            ("CROMER KNOLL GP", 1540.0),
            ("DRAUPNE FM", 1544.0),
            ("SOGNEFJORD FM", 1549.0),
            ("HEATHER FM", 1600.0),
        ],
        "survey_id": "31_2-9_zloc_verified_table_4_4",
    },
}


def verify_frozen_hashes(hashes=None):
    """Fail closed when a frozen projection file differs from its pinned SHA-256."""
    for path, expected in (FROZEN_HASHES if hashes is None else hashes).items():
        actual = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        if actual != expected:
            raise ValueError(f"Freeze hash mismatch for {Path(path).name}")


def git_blob_sha1(raw):
    return hashlib.sha1(f"blob {len(raw)}\0".encode("ascii") + raw, usedforsecurity=False).hexdigest()


def verify_las_file(path, spec):
    """Verify the local pinned LAS size, SHA-256 and git blob; never downloads."""
    raw = Path(path).read_bytes()
    if len(raw) != spec["size"] or hashlib.sha256(raw).hexdigest() != spec["sha256"]:
        raise ValueError(f"{spec['las_name']} does not match the pinned LAS size and SHA-256")
    if git_blob_sha1(raw) != spec["git_blob"]:
        raise ValueError(f"{spec['las_name']} does not match the pinned git blob")
    return raw


def project_columns(text, required, window=None):
    """Only extract the requested columns of a pinned single-line LAS2."""
    columns, selected, section, indices = [], [], "", None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("~"):
            section = line[1:2].upper()
            continue
        if section == "C":
            mnemonic, _, tail = line.partition(".")
            unit = tail.split(":", 1)[0].split()
            columns.append((mnemonic.strip().upper(), unit[0].upper() if unit else ""))
        elif section == "A":
            if indices is None:
                indices = []
                for name, expected_unit in required:
                    matches = [i for i, col in enumerate(columns) if col[0] == name]
                    if len(matches) != 1:
                        raise ValueError(f"Expected exactly one {name} column")
                    index = matches[0]
                    if expected_unit is not None and columns[index][1] != expected_unit:
                        raise ValueError(f"Unexpected unit for {name}: {columns[index][1]}")
                    indices.append(index)
            row = line.split()
            if len(row) != len(columns):
                raise ValueError("Expected an unwrapped row with declared columns")
            values = tuple(float(row[i]) for i in indices)
            if window is None or window[0] <= values[0] <= window[1]:
                selected.append(values)
    if window is not None:
        if len(selected) < 2 or any(b[0] <= a[0] for a, b in zip(selected, selected[1:])):
            raise ValueError("Expected ascending unique MD in the declared slice")
        if selected[0][0] - window[0] > MAX_BRACKET_GAP_M or window[1] - selected[-1][0] > MAX_BRACKET_GAP_M:
            raise ValueError("LAS does not cover the declared slice within 0.2 m")
    return selected


def min_curv_tvdss(survey, kb_m):
    """Minimum-curvature TVDSS (m, positive down) at each survey station.

    Integrates from the surface origin (MD 0, inclination 0, azimuth 0) with the
    standard minimum-curvature radius factor. Returns ``[(md_m, tvdss_m)]``.
    """
    stations = [(0.0, 0.0, 0.0)]
    for md, inc, azi in survey:
        values = (float(md), float(inc), float(azi))
        if not all(math.isfinite(value) for value in values):
            raise ValueError("Survey station values must be finite")
        if values[0] <= stations[-1][0]:
            raise ValueError("Survey MD must be strictly increasing")
        stations.append(values)
    result = []
    tvd = 0.0
    for (md1, inc1, azi1), (md2, inc2, azi2) in zip(stations, stations[1:]):
        inc1, inc2 = math.radians(inc1), math.radians(inc2)
        azi1, azi2 = math.radians(azi1), math.radians(azi2)
        cos_dogleg = math.cos(inc2 - inc1) - math.sin(inc1) * math.sin(inc2) * (1.0 - math.cos(azi2 - azi1))
        cos_dogleg = max(-1.0, min(1.0, cos_dogleg))
        dogleg = math.acos(cos_dogleg)
        ratio = 1.0 if dogleg < 1e-12 else (2.0 / dogleg) * math.tan(dogleg / 2.0)
        tvd += 0.5 * (md2 - md1) * (math.cos(inc1) + math.cos(inc2)) * ratio
        result.append((md2, tvd - kb_m))
    return result


def datum_residuals(las_rows, shell_stations, min_md_m=DATUM_MIN_MD_M, max_gap_m=MAX_BRACKET_GAP_M):
    """Compare LAS -Z_LOC with shell minimum-curvature TVDSS at stations with MD >= min_md_m."""
    md = [row[0] for row in las_rows]
    result = []
    for point, shell_tvd in shell_stations:
        if point < min_md_m:
            continue
        j = bisect.bisect_left(md, point)
        if not 0 < j < len(las_rows):
            raise ValueError("Datum station outside LAS coverage")
        a_md, a_z = las_rows[j - 1]
        b_md, b_z = las_rows[j]
        if b_md - a_md > max_gap_m or any(not math.isfinite(z) or z == NULL for z in (a_z, b_z)):
            raise ValueError("Datum station lacks two usable bracketing samples")
        tvd = -(a_z + (b_z - a_z) * (point - a_md) / (b_md - a_md))
        result.append({
            "md_rkb_m": point,
            "shell_mc_tvdss_m": shell_tvd,
            "las_tvdss_m": tvd,
            "difference_m": tvd - shell_tvd,
        })
    return result


def datum_alignment(las_rows, shell_stations, max_diff_m=MAX_DATUM_ANCHOR_DIFF_M):
    """Fail-closed summary of the LAS versus shell survey datum tie."""
    try:
        residuals = datum_residuals(las_rows, shell_stations)
    except ValueError as exc:
        return {
            "aligned": False,
            "max_allowed_offset_m": max_diff_m,
            "max_abs_difference_m": None,
            "reason": str(exc),
            "stations": [],
        }
    if not residuals:
        return {
            "aligned": False,
            "max_allowed_offset_m": max_diff_m,
            "max_abs_difference_m": None,
            "reason": "No survey station with MD >= 1100 m",
            "stations": [],
        }
    max_abs = max(abs(row["difference_m"]) for row in residuals)
    aligned = max_abs <= max_diff_m and all(math.isfinite(row["difference_m"]) for row in residuals)
    return {
        "aligned": aligned,
        "max_allowed_offset_m": max_diff_m,
        "max_abs_difference_m": max_abs,
        "reason": None if aligned else "Datum difference exceeds the allowed offset",
        "stations": residuals,
    }


def survey_stations(rows, max_stations=MAX_SURVEY_STATIONS):
    """Convert verified DEPT/Z_LOC slice rows into (md, TVDSS) reference-survey stations."""
    if len(rows) < 2:
        raise ValueError("Need at least two survey stations")
    stations = [(float(md), -float(z)) for md, z in rows]
    if len(stations) > max_stations:
        indices = [(i * (len(stations) - 1)) // (max_stations - 1) for i in range(max_stations)]
        stations = [stations[i] for i in indices]
    for (a_md, a_tvd), (b_md, b_tvd) in zip(stations, stations[1:]):
        if b_md <= a_md or b_tvd <= a_tvd:
            raise ValueError("Survey stations must have strictly increasing MD and TVDSS")
        if b_tvd - a_tvd > (b_md - a_md) + 0.001:
            raise ValueError("TVDSS cannot increase faster than distance along the hole")
    return stations


def blind_las(rows):
    """Fresh LAS with measured depth and gamma ray only."""
    step = rows[1][0] - rows[0][0] if len(rows) > 1 else 0.152
    return (
        "~V\nVERS. 2.0 : version\nWRAP. NO : unwrapped\n"
        f"~W\nSTRT.M {rows[0][0]} : start\nSTOP.M {rows[-1][0]} : stop\n"
        f"STEP.M {step:g} : nominal spacing\nNULL. {NULL} : missing\n"
        "~C\nDEPT.M : measured depth\nGR.GAPI : measured gamma ray\n~A\n"
        + "".join(f"{md} {gr if math.isfinite(gr) else NULL}\n" for md, gr in rows)
    ).encode("ascii")


def reference_tvdss(target_rows, reference_tops, max_gap_m=MAX_BRACKET_GAP_M):
    """Interpolate target -Z_LOC TVDSS at each published reference top MD (post-prediction only)."""
    md = [row[0] for row in target_rows]
    result = {}
    for name, point in reference_tops:
        j = bisect.bisect_left(md, point)
        if not 0 < j < len(target_rows):
            raise ValueError(f"Reference top {name} outside LAS coverage")
        a_md, a_z = target_rows[j - 1]
        b_md, b_z = target_rows[j]
        if b_md - a_md > max_gap_m or any(not math.isfinite(z) or z == NULL for z in (a_z, b_z)):
            raise ValueError(f"Reference top {name} lacks clean bracketing")
        result[name] = -(a_z + (b_z - a_z) * (point - a_md) / (b_md - a_md))
    return result


def score_projection(markers, target_ref_tvdss, tolerance_m=TOLERANCE_TVDSS_M):
    """Bucket returned markers as matched, mismatched, abstained or unreferenced."""
    matched, mismatched, abstained, not_in_target_reference = [], [], [], []
    abstention_reasons = {}
    for marker in markers:
        marker_id = marker["marker_id"]
        status = marker["status"]
        target_tvdss = marker.get("target_tvdss_m")
        similarity = marker.get("similarity")
        if marker_id not in target_ref_tvdss:
            category = "unconfirmed_candidate" if status == "candidate" else "abstained_absent_formation"
            not_in_target_reference.append({
                "marker_id": marker_id,
                "status": status,
                "category": category,
                "target_tvdss_m": target_tvdss,
                "similarity": similarity,
            })
            continue
        reference_tvdss = target_ref_tvdss[marker_id]
        if status != "candidate":
            abstained.append({
                "marker_id": marker_id,
                "reason": status,
                "reference_tvdss_m": reference_tvdss,
            })
            abstention_reasons[status] = abstention_reasons.get(status, 0) + 1
            continue
        if target_tvdss is None or not math.isfinite(target_tvdss) or not math.isfinite(reference_tvdss):
            raise ValueError(f"Candidate {marker_id} lacks finite target or reference TVDSS")
        signed_error = target_tvdss - reference_tvdss
        abs_error = abs(signed_error)
        row = {
            "marker_id": marker_id,
            "target_tvdss_m": target_tvdss,
            "reference_tvdss_m": reference_tvdss,
            "signed_error_m": signed_error,
            "abs_error_m": abs_error,
            "similarity": similarity,
        }
        if abs_error <= tolerance_m:
            matched.append(row)
        else:
            mismatched.append(row)

    def errors(rows):
        if not rows:
            return None, None, None
        signed = [row["signed_error_m"] for row in rows]
        absolute = [row["abs_error_m"] for row in rows]
        mae = sum(absolute) / len(rows)
        rmse = math.sqrt(sum(value * value for value in signed) / len(rows))
        bias = sum(signed) / len(rows)
        return mae, rmse, bias

    matched_mae, matched_rmse, matched_bias = errors(matched)
    mismatched_mae, _, _ = errors(mismatched)
    scorable = len(matched) + len(mismatched) + len(abstained)
    return {
        "tolerance_m": tolerance_m,
        "total_source_markers": len(markers),
        "scorable_reference_markers": scorable,
        "matched_count": len(matched),
        "mismatched_count": len(mismatched),
        "abstained_count": len(abstained),
        "not_in_target_reference_count": len(not_in_target_reference),
        "candidate_count": sum(1 for marker in markers if marker["status"] == "candidate"),
        "abstention_reasons": dict(sorted(abstention_reasons.items())),
        "matched_mae_m": matched_mae,
        "matched_rmse_m": matched_rmse,
        "matched_signed_bias_m": matched_bias,
        "mismatched_mae_m": mismatched_mae,
        "matched": matched,
        "mismatched": mismatched,
        "abstained": abstained,
        "not_in_target_reference": not_in_target_reference,
    }


def symmetry_check(forward_score, reverse_score):
    """Compare forward and reverse scoring outcomes per marker (formation)."""
    def buckets(score):
        result = {}
        for bucket in ("matched", "mismatched", "abstained", "not_in_target_reference"):
            for row in score[bucket]:
                result[row["marker_id"]] = (bucket, row)
        return result

    forward, reverse = buckets(forward_score), buckets(reverse_score)
    names = list(dict.fromkeys([*forward, *reverse]))
    counts = {
        bucket: {"forward": 0, "reverse": 0}
        for bucket in ("matched", "mismatched", "abstained", "not_in_target_reference")
    }
    formations = []
    same = 0
    for name in names:
        f = forward.get(name)
        r = reverse.get(name)
        f_bucket = f[0] if f else "absent"
        r_bucket = r[0] if r else "absent"
        if f_bucket == r_bucket:
            same += 1
        if f_bucket in counts:
            counts[f_bucket]["forward"] += 1
        if r_bucket in counts:
            counts[r_bucket]["reverse"] += 1
        formations.append({
            "marker_id": name,
            "forward": f_bucket,
            "reverse": r_bucket,
            "same_outcome": f_bucket == r_bucket,
            "forward_target_tvdss_m": f[1].get("target_tvdss_m") if f else None,
            "reverse_target_tvdss_m": r[1].get("target_tvdss_m") if r else None,
            "forward_reference_tvdss_m": f[1].get("reference_tvdss_m") if f else None,
            "reverse_reference_tvdss_m": r[1].get("reference_tvdss_m") if r else None,
        })
    return {
        "compared_markers": len(names),
        "same_outcome_count": same,
        "same_outcome_fraction": (same / len(names)) if names else None,
        "outcome_counts": counts,
        "formations": formations,
    }


def checked(response, stage):
    if not response.is_success:
        raise RuntimeError(f"{stage} failed ({response.status_code}): {response.text[:280]}")
    return response.json()


def _create_preview_well(client, project_id, spec):
    well = checked(client.post("/api/wells/", json={
        "project_id": project_id,
        "name": spec["label"],
        "depth_unit": "M",
        "unit_system": "si",
    }), f"{spec['key']} well")
    path = f"/api/wells/{well['id']}"
    uploaded = checked(client.post(
        f"{path}/upload-las",
        files={"file": (f"{spec['key']}-depth-gr.las", blind_las(spec["rows"]), "text/plain")},
    ), f"{spec['key']} LAS upload")
    receipt = uploaded["import_receipt"]
    if receipt["depth"]["unit"] != "M" or uploaded["curves"] != ["DEPT", "GR"]:
        raise ValueError("Blind input must contain only metre-depth and GR")
    if receipt["samples_imported"] != len(spec["rows"]):
        raise ValueError("Accepted samples do not match the declared blind slice")
    qc = checked(client.get(f"{path}/advanced-qc"), f"{spec['key']} QC")
    if qc["log_run_id"] != uploaded["log_run_id"]:
        raise ValueError("QC did not evaluate the uploaded log run")
    gr = qc["curve_stats"]["GR"]
    if gr["valid_points"] != len(spec["rows"]) or gr["missing_points"] != 0:
        raise ValueError("Blind GR QC does not match the missing-free input")
    if checked(client.get(f"{path}/tops"), f"{spec['key']} tops") != []:
        raise ValueError("Blind well unexpectedly contains stored formation tops")
    return {
        "well_id": well["id"],
        "log_run_id": uploaded["log_run_id"],
        "import_receipt": receipt,
        "qc": {
            "log_run_id": qc["log_run_id"],
            "gr_valid": gr["valid_points"],
            "gr_missing": gr["missing_points"],
        },
    }


def _well_payload(spec, created):
    return {
        "well_id": created["well_id"],
        "log_run_id": created["log_run_id"],
        "md_mnemonic": "DEPT",
        "survey": {
            "survey_id": spec["survey_id"],
            "vertical_datum_id": VERTICAL_DATUM_ID,
            "md_unit": "m",
            "md_registration_verified": True,
            "stations": [[md, tvd] for md, tvd in spec["stations"]],
        },
    }


def _markers_payload(markers):
    return [{"marker_id": marker_id, "source_md": float(source_md)} for marker_id, source_md in markers]


def run_pair_preview(client, source, target, forward_tops, reverse_tops,
                     target_search_tvdss_m=TARGET_SEARCH_TVDSS_M,
                     project_name="Troll West cross-well benchmark"):
    """Upload two blind depth/GR logs once and run the read-only preview in both directions.

    ``source`` and ``target`` are dicts with ``key``, ``label``, ``rows`` (md, gr),
    ``stations`` (md, tvdss) and ``survey_id``. ``forward_tops`` and ``reverse_tops``
    are lists of (marker_id, source_md) for the source well of each direction.
    """
    project = checked(client.post("/api/projects/", json={"name": project_name}), "project")
    created_source = _create_preview_well(client, project["id"], source)
    created_target = _create_preview_well(client, project["id"], target)

    forward_payload = {
        "source": _well_payload(source, created_source),
        "target": _well_payload(target, created_target),
        "source_tops": _markers_payload(forward_tops),
        "target_search_tvdss_m": list(target_search_tvdss_m),
    }
    forward = checked(
        client.post(CORRELATION_PREVIEW_PATH, json=forward_payload), "forward projection preview"
    )
    reverse_payload = {
        "source": _well_payload(target, created_target),
        "target": _well_payload(source, created_source),
        "source_tops": _markers_payload(reverse_tops),
        "target_search_tvdss_m": list(target_search_tvdss_m),
    }
    reverse = checked(
        client.post(CORRELATION_PREVIEW_PATH, json=reverse_payload), "reverse projection preview"
    )

    for label, body, expected_source, expected_target in (
        ("forward", forward, created_source, created_target),
        ("reverse", reverse, created_target, created_source),
    ):
        if body.get("preview_only") is not True or body.get("survey_provenance") != "caller_supplied":
            raise ValueError(f"{label} preview did not return the read-only caller-supplied contract")
        if body["source_log_run_id"] != expected_source["log_run_id"] or body["target_log_run_id"] != expected_target["log_run_id"]:
            raise ValueError(f"{label} preview resolved different log runs")
        if body["projection"]["method"] != METHOD:
            raise ValueError(f"{label} preview method is not frozen {METHOD}")

    source_tops_after = checked(
        client.get(f"/api/wells/{created_source['well_id']}/tops"), f"{source['key']} tops after preview"
    )
    target_tops_after = checked(
        client.get(f"/api/wells/{created_target['well_id']}/tops"), f"{target['key']} tops after preview"
    )
    if source_tops_after or target_tops_after:
        raise ValueError("Read-only preview left stored formation tops")

    return {
        "project_id": project["id"],
        "source": created_source,
        "target": created_target,
        "forward": {
            "direction": "forward",
            "source_key": source["key"],
            "target_key": target["key"],
            "response": forward,
        },
        "reverse": {
            "direction": "reverse",
            "source_key": target["key"],
            "target_key": source["key"],
            "response": reverse,
        },
        "formation_tops_after_preview": {
            "source": len(source_tops_after),
            "target": len(target_tops_after),
        },
    }


def _source_report(spec):
    return {
        "las": spec["url"],
        "git_blob": spec["git_blob"],
        "sha256": spec["sha256"],
        "size": spec["size"],
        "sodir": spec["sodir_url"],
        "completion_report": spec["completion_report_url"],
        "kb_m": spec["kb_m"],
        "table_4_4_survey": spec["table_4_4_survey"],
        "reference_tops_md_rkb_m": spec["reference_tops_md_rkb_m"],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("las_31_2_7", type=Path, help="pinned FORCE 31/2-7 LAS; never auto-downloaded")
    parser.add_argument("las_31_2_9", type=Path, help="pinned FORCE 31/2-9 LAS; never auto-downloaded")
    args = parser.parse_args()

    verify_frozen_hashes()
    raws = {
        "31_2-7": verify_las_file(args.las_31_2_7, WELLS["31_2-7"]),
        "31_2-9": verify_las_file(args.las_31_2_9, WELLS["31_2-9"]),
    }

    input_summary, datum_verification, slices = {}, {}, {}
    for key in ("31_2-7", "31_2-9"):
        spec = WELLS[key]
        text = raws[key].decode("utf-8-sig")
        slice_rows = project_columns(text, [("DEPT", "M"), ("GR", "GAPI")], window=LAS_SLICE_MD_M)
        missing_gr = sum(1 for md, gr in slice_rows if not math.isfinite(gr) or gr == NULL)
        if missing_gr:
            raise ValueError(f"{key} has missing GR in the blind slice")
        full_coords = project_columns(text, [("DEPT", "M"), ("Z_LOC", None)])
        if any(b[0] <= a[0] for a, b in zip(full_coords, full_coords[1:])):
            raise ValueError(f"{key} full LAS MD is not strictly increasing")
        slice_coords = project_columns(text, [("DEPT", "M"), ("Z_LOC", None)], window=LAS_SLICE_MD_M)
        shell = min_curv_tvdss(spec["table_4_4_survey"], spec["kb_m"])
        datum_verification[key] = datum_alignment(full_coords, shell)
        stations = survey_stations(slice_coords)
        slices[key] = {"rows": slice_rows, "coords": slice_coords, "stations": stations}
        input_summary[key] = {
            "las_file": spec["las_name"],
            "npdid": spec["npdid"],
            "size": spec["size"],
            "sha256": spec["sha256"],
            "git_blob": spec["git_blob"],
            "slice_md_m": [slice_rows[0][0], slice_rows[-1][0]],
            "slice_samples": len(slice_rows),
            "missing_gr": missing_gr,
            "survey_stations": len(stations),
        }

    datum_aligned = all(check["aligned"] for check in datum_verification.values())
    if not datum_aligned:
        print(json.dumps({
            "status": "abstained_datum_misalignment",
            "datum_aligned": False,
            "parameters": {"las_slice_md_m": LAS_SLICE_MD_M, "max_datum_anchor_diff_m": MAX_DATUM_ANCHOR_DIFF_M},
            "input_verification": input_summary,
            "datum_verification": datum_verification,
            "scores": None,
        }, indent=2, allow_nan=False))
        return 1

    if {"backend.main", "backend.database", "database"} & sys.modules.keys():
        raise RuntimeError("Run the benchmark in a fresh process")
    sys.path.insert(0, str(ROOT))
    with tempfile.TemporaryDirectory(prefix="borelia-troll-crosswell-") as scratch:
        for env_key in list(os.environ):
            if env_key.startswith(("BORELIA_", "AUTH_", "OTEL_")):
                del os.environ[env_key]
        os.environ.update({
            "BORELIA_DB_PATH": str(Path(scratch) / "benchmark.db"),
            "BORELIA_ARTIFACT_DIR": str(Path(scratch) / "artifacts"),
            "BORELIA_ENV": "test",
            "AUTH_MODE": "header",
        })
        from fastapi.testclient import TestClient

        from backend.database import engine
        from backend.main import app
        from backend.version import __version__

        try:
            with TestClient(app, headers={"X-User-Role": "admin"}) as client:
                run = run_pair_preview(
                    client,
                    {
                        "key": "31_2-7",
                        "label": WELLS["31_2-7"]["label"],
                        "rows": slices["31_2-7"]["rows"],
                        "stations": slices["31_2-7"]["stations"],
                        "survey_id": WELLS["31_2-7"]["survey_id"],
                    },
                    {
                        "key": "31_2-9",
                        "label": WELLS["31_2-9"]["label"],
                        "rows": slices["31_2-9"]["rows"],
                        "stations": slices["31_2-9"]["stations"],
                        "survey_id": WELLS["31_2-9"]["survey_id"],
                    },
                    WELLS["31_2-7"]["reference_tops_md_rkb_m"],
                    WELLS["31_2-9"]["reference_tops_md_rkb_m"],
                )
        finally:
            engine.dispose()

    # Reference TVDSS values are derived only after both blind predictions have returned.
    forward_ref = reference_tvdss(
        slices["31_2-9"]["coords"], WELLS["31_2-9"]["reference_tops_md_rkb_m"]
    )
    reverse_ref = reference_tvdss(
        slices["31_2-7"]["coords"], WELLS["31_2-7"]["reference_tops_md_rkb_m"]
    )
    forward_markers = run["forward"]["response"]["projection"]["markers"]
    reverse_markers = run["reverse"]["response"]["projection"]["markers"]
    forward_score = score_projection(forward_markers, forward_ref, TOLERANCE_TVDSS_M)
    reverse_score = score_projection(reverse_markers, reverse_ref, TOLERANCE_TVDSS_M)
    symmetry = symmetry_check(forward_score, reverse_score)

    report = {
        "app_version": __version__,
        "scope": (
            "frozen opt-in cross-well GR-shape projection benchmark on Troll West 31/2-7 <-> 31/2-9; "
            "target formation tops are withheld from the API and used only after prediction"
        ),
        "method": METHOD,
        "parameters": {
            "las_slice_md_m": LAS_SLICE_MD_M,
            "target_search_tvdss_m": TARGET_SEARCH_TVDSS_M,
            "tolerance_tvdss_m": TOLERANCE_TVDSS_M,
            "max_datum_anchor_diff_m": MAX_DATUM_ANCHOR_DIFF_M,
            "vertical_datum_id": VERTICAL_DATUM_ID,
            "md_unit": "m",
            "kb_m": 25.0,
        },
        "frozen_hashes": {
            str(path.relative_to(ROOT)): expected for path, expected in FROZEN_HASHES.items()
        },
        "sources": {
            "31/2-7": _source_report(WELLS["31_2-7"]),
            "31/2-9": _source_report(WELLS["31_2-9"]),
        },
        "input_verification": input_summary,
        "datum_verification": datum_verification,
        "api_preview": {
            "preview_only": (
                run["forward"]["response"]["preview_only"] and run["reverse"]["response"]["preview_only"]
            ),
            "survey_provenance": run["forward"]["response"]["survey_provenance"],
            "formation_tops_after_preview": run["formation_tops_after_preview"],
            "wells": {
                "source": {
                    "well_id": run["source"]["well_id"],
                    "log_run_id": run["source"]["log_run_id"],
                    "qc": run["source"]["qc"],
                },
                "target": {
                    "well_id": run["target"]["well_id"],
                    "log_run_id": run["target"]["log_run_id"],
                    "qc": run["target"]["qc"],
                },
            },
        },
        "forward_31_2_7_to_31_2_9": {
            "source": "31/2-7",
            "target": "31/2-9",
            "projection": run["forward"]["response"]["projection"],
            "target_reference_tvdss_m": forward_ref,
            "score": forward_score,
        },
        "reverse_31_2_9_to_31_2_7": {
            "source": "31/2-9",
            "target": "31/2-7",
            "projection": run["reverse"]["response"]["projection"],
            "target_reference_tvdss_m": reverse_ref,
            "score": reverse_score,
        },
        "symmetry_check": symmetry,
        "interpretation": (
            "Frozen gr_shape_tvdss_v1 projections scored against published target tops within "
            "1.5 m TVDSS; candidates need geological review and are not stored as formation tops."
        ),
    }
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
