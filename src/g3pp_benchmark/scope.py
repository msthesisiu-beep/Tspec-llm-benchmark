"""Versioned, hash-pinned scope policy shared by every reduced-scope consumer."""

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path

import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from g3pp_benchmark.ingestion.grounding import load_verified_manifest, normalize_with_offsets
from g3pp_benchmark.utils.hashing import sha256_file

EXCLUDED_FRAGMENT = "38523-1-j00_s07011326-s070114.docx"
AUDIT_FILES = (
    "summary.json", "page_text.parquet", "paragraph_provenance.parquet",
    "clause_page_map.parquet", "evidence_passages.jsonl", "unresolved_passages.jsonl",
    "markdown_pdf_alignment.jsonl",
)
REFERENCE = re.compile(
    r"\b(?:clauses?|subclauses?|sections?|annex|tables?|figures?|TS|TR|see|refer\w*|"
    r"above|below|following|previous|elsewhere|respectively)\b"
    r"|\[\s*\d+(?:\s*[-,]\s*\d+)*\s*\]|\b\d+(?:\.\d+){2,}\b",
    re.IGNORECASE,
)


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, value) -> None:
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, indent=2, ensure_ascii=False)
        stream.write("\n")


def read_rows(path: Path):
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            yield json.loads(line)


def text_hash(text: str) -> str:
    return hashlib.sha256(normalize_with_offsets(text)[0].encode()).hexdigest()


class Component(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_filename: str
    source_sha256: str
    document_id: str
    specification_number: str
    specification_version: str
    canonical_pdf_sha256: str
    first_page: int = Field(ge=1)
    last_page: int = Field(ge=1)


class ScopePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid")
    policy_id: str
    schema_version: int
    excluded_fragment: str
    exclusion_reason: str
    baseline_audit: str
    exclusion_baseline: str
    pinned_files: dict[str, str]
    included_components: list[Component]
    minimum_coverage: float
    pilot_size: int
    minimum_human_reviewers: int
    review_policy: str


def component_inventory(audit: Path) -> list[Component]:
    names = list(Component.model_fields)
    columns = [name for name in names if name not in {"first_page", "last_page"}]
    frame = pd.read_parquet(audit / "page_text.parquet", columns=[*columns, "physical_pdf_page"])
    components = []
    for _, group in frame.groupby("source_filename", sort=True):
        if any(group[key].nunique() != 1 for key in columns):
            raise ValueError("Inconsistent component identities in baseline")
        first = group.iloc[0]
        pages = sorted(group["physical_pdf_page"].tolist())
        if pages != list(range(pages[0], pages[-1] + 1)):
            raise ValueError("Noncontiguous source component pages")
        components.append(Component(
            **{name: first[name] for name in columns}, first_page=pages[0], last_page=pages[-1],
        ))
    return components


def create_policy(root: Path, baseline: Path, exclusion_baseline: Path, output: Path) -> dict:
    from g3pp_benchmark.config import load_config

    root, baseline, exclusion_baseline = root.resolve(), baseline.resolve(), exclusion_baseline.resolve()
    load_verified_manifest(root / "data/input/source_manifest.csv", root)
    settings, _ = load_config(root / "config/benchmark.yaml")
    original, excluded = read_json(baseline / "summary.json"), read_json(exclusion_baseline / "summary.json")
    if original["only_sources"] is not None or excluded["only_sources"] != [EXCLUDED_FRAGMENT]:
        raise ValueError("Require the full historical audit and the failing-fragment baseline")
    fragment = next(
        item for item in excluded["markdown_fragments"]
        if item["markdown_filename"] == EXCLUDED_FRAGMENT.replace(".docx", ".md")
    )
    if fragment["coverage"] >= .95:
        raise ValueError("The proposed exclusion no longer has the recorded gate failure")
    components = component_inventory(baseline)
    if sum(c.source_filename == EXCLUDED_FRAGMENT for c in components) != 1:
        raise ValueError("Missing or ambiguous excluded component")
    pins = {
        str(folder / name): sha256_file(folder / name)
        for folder in (baseline, exclusion_baseline) for name in AUDIT_FILES
    }
    for path in (root / "data/input/source_manifest.csv",
                 root / "data/interim/pilot_conversion_results.json", root / "config/benchmark.yaml"):
        pins[str(path)] = sha256_file(path)
    policy = ScopePolicy(
        policy_id="rel19-reduced-scope-v1", schema_version=1, excluded_fragment=EXCLUDED_FRAGMENT,
        exclusion_reason=(
            f"Markdown coverage {fragment['coverage']:.8%} is below 95%; incomplete legacy "
            "equation/image provenance. Temporary fragment exclusion, not a full-spec exclusion."
        ),
        baseline_audit=str(baseline), exclusion_baseline=str(exclusion_baseline), pinned_files=pins,
        included_components=[c for c in components if c.source_filename != EXCLUDED_FRAGMENT],
        minimum_coverage=.95, pilot_size=5, minimum_human_reviewers=settings.minimum_human_reviewers,
        review_policy=(
            "Five definition questions; two or more distinct human reviewers per question. "
            "Every decision must approve before scaling candidates. No automatic gold promotion."
        ),
    )
    write_json(output, policy.model_dump(mode="json"))
    return policy.model_dump(mode="json")


class Scope:
    def __init__(self, path: Path):
        self.path = path.resolve()
        self.sha256 = sha256_file(self.path)
        self.policy = ScopePolicy.model_validate(read_json(self.path))
        p = self.policy
        if (p.policy_id != "rel19-reduced-scope-v1" or p.schema_version != 1
                or p.minimum_coverage != .95 or p.pilot_size != 5
                or p.minimum_human_reviewers < 2 or p.excluded_fragment != EXCLUDED_FRAGMENT):
            raise ValueError("Unsupported or weakened reduced-scope policy")
        expected_pins = {
            str(Path(folder) / name)
            for folder in (p.baseline_audit, p.exclusion_baseline) for name in AUDIT_FILES
        }
        manifests = [Path(name) for name in p.pinned_files
                     if Path(name).parts[-3:] == ("data", "input", "source_manifest.csv")]
        if len(manifests) != 1:
            raise ValueError("Policy must pin exactly one project source manifest")
        self.root = manifests[0].parents[2]
        expected_pins.update(str(self.root / name) for name in (
            "data/input/source_manifest.csv", "data/interim/pilot_conversion_results.json",
            "config/benchmark.yaml",
        ))
        if not expected_pins <= p.pinned_files.keys():
            raise ValueError("Policy does not pin every baseline artifact")
        self.verify_pins()
        inventory = component_inventory(Path(p.baseline_audit))
        expected = [c for c in inventory if c.source_filename != p.excluded_fragment]
        if p.included_components != expected or not expected:
            raise ValueError("Allowlist differs from the baseline minus the single excluded fragment")
        self.components = {c.source_filename: c for c in expected}
        self.excluded = next(c for c in inventory if c.source_filename == p.excluded_fragment)
        self.blocked_clauses, self.blocked_text = set(), set()
        for filename in ("evidence_passages.jsonl", "unresolved_passages.jsonl"):
            for row in read_rows(Path(p.exclusion_baseline) / filename):
                if row["source_filename"] != p.excluded_fragment:
                    raise ValueError("Exclusion baseline contains a different fragment")
                self.blocked_text.add(text_hash(row["source_text"]))
                if row["clause"]:
                    self.blocked_clauses.add(row["clause"])
        self.verify_frozen_inputs()

    def verify_pins(self) -> None:
        for name, expected in self.policy.pinned_files.items():
            if sha256_file(Path(name)) != expected:
                raise ValueError(f"Pinned baseline/configuration changed: {name}")

    def verify_frozen_inputs(self) -> None:
        load_verified_manifest(self.root / "data/input/source_manifest.csv", self.root)
        checked = {}
        for row in read_rows(Path(self.policy.baseline_audit) / "markdown_pdf_alignment.jsonl"):
            path, expected = row["markdown_path"], row["markdown_sha256"]
            if path not in checked:
                if sha256_file(self.root / path) != expected:
                    raise ValueError(f"Frozen Markdown changed: {path}")
                checked[path] = expected
            elif checked[path] != expected:
                raise ValueError("Baseline has inconsistent Markdown hashes")

    def require_record(self, row: dict) -> None:
        component = self.components.get(row.get("source_filename"))
        if component is None:
            raise ValueError("Evidence source is excluded or not allowlisted")
        for key in ("document_id", "source_sha256", "specification_number",
                    "specification_version", "canonical_pdf_sha256"):
            if row.get(key) != getattr(component, key):
                raise ValueError(f"Evidence scope identity mismatch: {key}")
        spans = row.get("evidence_spans") or []
        for span in [row, *spans]:
            page = span.get("physical_pdf_page")
            if type(page) is not int or not component.first_page <= page <= component.last_page:
                raise ValueError("Evidence page lies outside its included component")

    def require_query(self, text: str) -> None:
        if self.policy.excluded_fragment.removesuffix(".docx").casefold() in text.casefold():
            raise ValueError("Query/answer explicitly targets the excluded fragment")
        if text_hash(text) in self.blocked_text:
            raise ValueError("Query/answer repeats an excluded source paragraph")
        for clause in re.findall(r"\b\d+(?:\.\d+)+\b", text):
            if any(clause == c or clause.startswith(c + ".") or c.startswith(clause + ".")
                   for c in self.blocked_clauses):
                raise ValueError("Query/answer targets an excluded or overlapping clause")

    def selection_reason(self, row: dict) -> str | None:
        self.require_record(row)
        if not (row.get("accepted_for_review") and row.get("pdf_provenance_verified")
                and row.get("technical_qa_eligible") and row.get("clause")):
            return "not_verified_technical_evidence"
        if (row.get("paragraph_kind") != "paragraph" or row.get("evidence_spans")
                or row.get("math_spans") or row.get("embedded_object_types")
                or row.get("math_requires_layout_verification")):
            return "higher_review_cost_structure"
        if text_hash(row["source_text"]) in self.blocked_text:
            return "duplicate_of_excluded_paragraph"
        if REFERENCE.search(row["source_text"]):
            return "unresolved_reference_dependency"
        if row.get("normalization_method") != "whitespace_ligatures_hard_hyphens_preserved":
            return "higher_review_cost_normalization"
        return None


def audit_metrics(audit: Path) -> dict:
    source, markdown = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0])
    source_hashes, markdown_hashes = defaultdict(hashlib.sha256), defaultdict(hashlib.sha256)
    for name in ("evidence_passages.jsonl", "unresolved_passages.jsonl"):
        for row in read_rows(audit / name):
            chars = len(normalize_with_offsets(row["source_text"])[0])
            source[row["source_filename"]][0] += chars
            source[row["source_filename"]][1] += chars if row["accepted_for_review"] else 0
            if row["accepted_for_review"]:
                source_hashes[row["source_filename"]].update(
                    json.dumps(row, sort_keys=True, ensure_ascii=False).encode() + b"\n",
                )
    for row in read_rows(audit / "markdown_pdf_alignment.jsonl"):
        chars = len(normalize_with_offsets(row["markdown_text"])[0])
        markdown[row["source_filename"]][0] += chars
        markdown[row["source_filename"]][1] += chars if row["accepted_for_review"] else 0
        if row["accepted_for_review"]:
            markdown_hashes[row["source_filename"]].update(
                json.dumps(row, sort_keys=True, ensure_ascii=False).encode() + b"\n",
            )
    return {
        name: {
            "source_eligible_characters": source[name][0],
            "source_accepted_characters": source[name][1],
            "source_coverage": source[name][1] / source[name][0],
            "markdown_eligible_characters": markdown[name][0],
            "markdown_accepted_characters": markdown[name][1],
            "markdown_coverage": markdown[name][1] / markdown[name][0],
            "source_acceptance_sha256": source_hashes[name].hexdigest(),
            "markdown_acceptance_sha256": markdown_hashes[name].hexdigest(),
        } for name in sorted(source)
    }
