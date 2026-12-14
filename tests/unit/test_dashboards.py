"""The Grafana dashboards (docker/grafana/dashboards) match the code: every
pagelore_* metric they query exists, with the labels they use, and the
files are what build_dashboards.py writes."""
import importlib.util
import json
import re
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
from prometheus_client.metrics import MetricWrapperBase

from utils import metrics

ROOT = Path(__file__).resolve().parents[2]
GRAFANA = ROOT / "docker" / "grafana"
DASHBOARDS = sorted((GRAFANA / "dashboards").glob("*.json"))
DATASOURCES = {"prometheus", "loki", "tempo", "-- Grafana --"}
# Labels Prometheus adds to every series, and the histogram bucket label.
TARGET_LABELS = {"instance", "job", "service", "le"}


def catalog():
    """{series name: label names} of every pagelore_* series the app makes."""
    names = {}
    for value in vars(metrics).values():
        if not isinstance(value, MetricWrapperBase):
            continue
        labels = set(value._labelnames)
        if value._type == "counter":
            names[value._name + "_total"] = labels
        elif value._type == "histogram":
            names[value._name + "_bucket"] = labels | {"le"}
            names[value._name + "_sum"] = names[value._name + "_count"] = labels
        elif value._type == "info":
            names[value._name + "_info"] = {
                "version", "python", "vectordb_backend", "embedding_provider",
                "embedding_model", "reranker", "llm", "auth_enabled"}
        else:
            names[value._name] = labels
    for family in metrics.DatabaseCollector(FakeEngine()).collect():
        for sample in family.samples:
            names.setdefault(sample.name, set()).update(sample.labels)
    return names


class FakeEngine:
    pool = SimpleNamespace(size=lambda: 5, checkedout=lambda: 1, checkedin=lambda: 4,
                           overflow=lambda: 0)

    @contextmanager
    def connect(self):
        rows = {
            "jobs": [SimpleNamespace(kind="upload", status="queued", n=2, oldest=3.0)],
            "documents": [SimpleNamespace(status="indexed", n=1, chunks=4)],
        }

        class Result:
            def __init__(self, data):
                self.data = data

            def all(self):
                return self.data

            def scalar_one(self):
                return self.data

        class Connection:
            def execute(self, statement):
                sql = str(statement)
                if "FROM jobs" in sql:
                    return Result(rows["jobs"])
                if "FROM documents" in sql:
                    return Result(rows["documents"])
                return Result(3)

        yield Connection()


def panels(board):
    for panel in board["panels"]:
        yield panel
        yield from panel.get("panels", [])


def queries(board):
    for panel in panels(board):
        for target in panel.get("targets", []):
            yield panel, target


@pytest.fixture(scope="module")
def boards():
    assert len(DASHBOARDS) >= 13
    return {path.stem: json.loads(path.read_text()) for path in DASHBOARDS}


def test_files_are_up_to_date(boards):
    spec = importlib.util.spec_from_file_location("build_dashboards",
                                                  GRAFANA / "build_dashboards.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.build() == boards, "run: python docker/grafana/build_dashboards.py"


def test_dashboards_are_well_formed(boards):
    uids = [board["uid"] for board in boards.values()]
    assert len(uids) == len(set(uids))
    for name, board in boards.items():
        ids = [panel["id"] for panel in panels(board)]
        assert len(ids) == len(set(ids)), name
        assert "pagelore" in board["tags"]
        for panel in panels(board):
            grid = panel["gridPos"]
            assert 0 <= grid["x"] and grid["x"] + grid["w"] <= 24, (name, panel["title"])
            datasource = panel.get("datasource")
            if datasource:
                assert datasource["uid"] in DATASOURCES, (name, panel["title"])
        for _, target in queries(board):
            query = target.get("expr") or target.get("query") or ""
            assert "$I" not in query, (name, query)


def _balanced(expr: str) -> bool:
    expr = re.sub(r'"(?:[^"\\]|\\.)*"', '""', expr)  # strings may hold any bracket
    pairs, stack = {")": "(", "]": "[", "}": "{"}, []
    for char in expr:
        if char in "([{":
            stack.append(char)
        elif char in pairs:
            if not stack or stack.pop() != pairs[char]:
                return False
    return not stack


def test_queries_use_existing_metrics_and_labels(boards):
    known = catalog()
    used = set()
    for name, board in boards.items():
        for panel, target in queries(board):
            if target.get("datasource", {}).get("uid") != "prometheus":
                continue
            expr = target["expr"]
            where = f"{name} / {panel['title']}: {expr}"
            assert _balanced(expr) and expr.count('"') % 2 == 0, where
            series = re.findall(r"\b(pagelore_[a-z_]+)(\{[^}]*\})?", expr)
            for metric, selector in series:
                assert metric in known, f"unknown metric {metric} in {where}"
                used.add(metric)
                for label in re.findall(r"([a-z_]+)\s*(?:=~|!~|!=|=)", selector):
                    assert label in known[metric] | TARGET_LABELS, \
                        f"{metric} has no label {label}: {where}"
            pagelore = {m for m, _ in series}
            if not pagelore:
                continue
            labels = set().union(*(known[m] for m in pagelore)) | TARGET_LABELS
            for group in re.findall(r"\bby \(([^)]*)\)", expr):
                for label in filter(None, (g.strip() for g in group.split(","))):
                    assert label in labels, f"grouping by unknown label {label}: {where}"
            for legend in re.findall(r"\{\{\s*([a-z_]+)\s*\}\}", target["legendFormat"]):
                assert legend in labels, f"legend uses unknown label {legend}: {where}"
    # Every metric the app records is on some dashboard.
    families = {re.sub(r"_(bucket|sum|count)$", "", m) for m in known}
    shown = {re.sub(r"_(bucket|sum|count)$", "", m) for m in used}
    assert families - shown == set()


def test_alert_rules_use_existing_metrics():
    yaml = pytest.importorskip("yaml")

    known = catalog()
    rules = yaml.safe_load((ROOT / "docker" / "prometheus" / "rules" / "pagelore.yml")
                           .read_text())
    for group in rules["groups"]:
        for rule in group["rules"]:
            assert _balanced(rule["expr"]), rule["alert"]
            for metric in re.findall(r"\b(pagelore_[a-z_]+)", rule["expr"]):
                assert metric in known, (rule["alert"], metric)


def test_monitoring_configs_parse():
    yaml = pytest.importorskip("yaml")

    for path in [ROOT / "docker" / "prometheus" / "prometheus.yml",
                 ROOT / "docker" / "loki" / "loki.yml", ROOT / "docker" / "tempo" / "tempo.yml",
                 *(GRAFANA / "provisioning").rglob("*.yml")]:
        assert isinstance(yaml.safe_load(path.read_text()), dict), path
    prometheus = yaml.safe_load((ROOT / "docker" / "prometheus" / "prometheus.yml").read_text())
    jobs = {job["job_name"] for job in prometheus["scrape_configs"]}
    assert {"pagelore", "qdrant", "postgres"} <= jobs
    datasources = yaml.safe_load(
        (GRAFANA / "provisioning" / "datasources" / "datasources.yml").read_text())
    assert {d["uid"] for d in datasources["datasources"]} == {"prometheus", "loki", "tempo"}
