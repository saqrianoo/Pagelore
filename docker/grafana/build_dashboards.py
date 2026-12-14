"""Write Pagelore's Grafana dashboards (docker/grafana/dashboards/*.json).

    python docker/grafana/build_dashboards.py

One dashboard per part of the system, all tagged ``pagelore`` and linked to
each other. Edit this file, not the JSON: Grafana loads the files at start
(provisioning/dashboards/dashboards.yml), and tests/unit/test_dashboards.py
checks that every Pagelore metric they use exists.

In the queries, ``$I`` stands for the instance filter (``instance=~"$instance"``).
"""
import json
from pathlib import Path
from typing import Dict, List, Optional

OUT = Path(__file__).resolve().parent / "dashboards"

PROM = {"type": "prometheus", "uid": "prometheus"}
LOKI = {"type": "loki", "uid": "loki"}
TEMPO = {"type": "tempo", "uid": "tempo"}

I = 'instance=~"$instance"'
RI = "$__rate_interval"


def _expr(expr: str) -> str:
    return expr.replace("$I", I)


# ------------------------- queries -------------------------

def rate(metric: str, by: str = "", match: str = "", window: str = RI) -> str:
    selector = f"{{$I{',' + match if match else ''}}}"
    inner = f"rate({metric}{selector}[{window}])"
    return f"sum by ({by}) ({inner})" if by else f"sum({inner})"


def quantile(q: float, histogram: str, by: str = "", match: str = "", window: str = RI) -> str:
    labels = f"le, {by}" if by else "le"
    selector = f"{{$I{',' + match if match else ''}}}"
    return (f"histogram_quantile({q}, sum by ({labels}) "
            f"(rate({histogram}_bucket{selector}[{window}])))")


def average(histogram: str, by: str = "", match: str = "", window: str = RI) -> str:
    """The mean of a histogram's observations over the window."""
    return (rate(histogram + "_sum", by, match, window) + " / "
            + rate(histogram + "_count", by, match, window))


def ratio(metric: str, bad: str, by: str = "", window: str = RI) -> str:
    """The share of ``metric``'s rate matching ``bad`` (0 when idle)."""
    return (f"({rate(metric, by, bad, window)} or {rate(metric, by, window=window)} * 0)"
            f" / clamp_min({rate(metric, by, window=window)}, 1e-9)")


def target(expr: str, legend: str = "", instant: bool = False, ref: str = "A",
           fmt: Optional[str] = None, exemplar: bool = False) -> dict:
    t = {"datasource": PROM, "expr": _expr(expr), "legendFormat": legend or "__auto",
         "refId": ref, "range": not instant, "instant": instant, "editorMode": "code"}
    if fmt:
        t["format"] = fmt
    if exemplar:
        t["exemplar"] = True
    return t


def loki_target(expr: str, ref: str = "A", legend: str = "", query_type: str = "range") -> dict:
    return {"datasource": LOKI, "expr": expr, "refId": ref, "queryType": query_type,
            "legendFormat": legend, "editorMode": "code"}


def tempo_target(query: str, ref: str = "A", limit: int = 20) -> dict:
    return {"datasource": TEMPO, "queryType": "traceql", "query": query, "refId": ref,
            "limit": limit, "tableType": "traces"}


# ------------------------- panels -------------------------

def _targets(queries) -> List[dict]:
    out = []
    for index, query in enumerate(queries):
        if isinstance(query, str):
            query = target(query)
        query = dict(query)
        query["refId"] = chr(ord("A") + index)
        out.append(query)
    return out


def timeseries(title: str, queries, unit: str = "short", w: int = 12, h: int = 8,
               stack: bool = False, bars: bool = False, description: str = "",
               min_zero: bool = True, legend_table: bool = False,
               no_value: Optional[str] = None) -> dict:
    custom = {"drawStyle": "bars" if bars else "line", "lineWidth": 1,
              "fillOpacity": 60 if bars else (25 if stack else 10), "showPoints": "never",
              "spanNulls": True, "stacking": {"mode": "normal" if stack else "none"},
              **({"axisSoftMin": 0} if min_zero else {})}
    defaults = {"unit": unit, "custom": custom}
    if no_value:
        defaults["noValue"] = no_value  # shown instead of "No data"
    return {
        "type": "timeseries", "title": title, "description": description,
        "datasource": PROM, "targets": _targets(queries),
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"legend": {"displayMode": "table" if legend_table else "list",
                               "placement": "right" if legend_table else "bottom",
                               "calcs": ["mean", "max"] if legend_table else []},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
        "_w": w, "_h": h,
    }


def stat(title: str, query, unit: str = "short", w: int = 4, h: int = 4,
         thresholds: Optional[List[tuple]] = None, mappings: Optional[list] = None,
         text_mode: str = "auto", description: str = "", decimals: Optional[int] = None,
         color_mode: str = "value", graph: bool = False) -> dict:
    steps = [{"color": color, "value": value} for value, color in
             (thresholds or [(None, "green")])]
    defaults = {"unit": unit, "thresholds": {"mode": "absolute", "steps": steps},
                "mappings": mappings or [], "color": {"mode": "thresholds"}}
    if decimals is not None:
        defaults["decimals"] = decimals
    return {
        "type": "stat", "title": title, "description": description, "datasource": PROM,
        "targets": _targets([query] if not isinstance(query, list) else query),
        "fieldConfig": {"defaults": defaults, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "textMode": text_mode, "colorMode": color_mode,
                    "graphMode": "area" if graph else "none", "justifyMode": "auto",
                    "orientation": "auto", "wideLayout": True},
        "_w": w, "_h": h,
    }


def table(title: str, query, w: int = 12, h: int = 8, description: str = "",
          value_name: str = "Value", unit: str = "short") -> dict:
    return {
        "type": "table", "title": title, "description": description, "datasource": PROM,
        "targets": _targets([query]),
        "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
        "options": {"showHeader": True, "cellHeight": "sm",
                    "sortBy": [{"displayName": value_name, "desc": True}]},
        "transformations": [
            {"id": "organize", "options": {"excludeByName": {"Time": True},
                                           "renameByName": {"Value": value_name}}}],
        "_w": w, "_h": h,
    }


def bargauge(title: str, query, unit: str = "short", w: int = 12, h: int = 8,
             description: str = "") -> dict:
    return {
        "type": "bargauge", "title": title, "description": description, "datasource": PROM,
        "targets": _targets([query]),
        "fieldConfig": {"defaults": {"unit": unit, "color": {"mode": "continuous-BlYlRd"},
                                     "min": 0}, "overrides": []},
        "options": {"displayMode": "gradient", "orientation": "horizontal",
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "showUnfilled": True, "valueMode": "color"},
        "_w": w, "_h": h,
    }


def piechart(title: str, query, unit: str = "short", w: int = 8, h: int = 8,
             description: str = "") -> dict:
    return {
        "type": "piechart", "title": title, "description": description, "datasource": PROM,
        "targets": _targets([query]),
        "fieldConfig": {"defaults": {"unit": unit}, "overrides": []},
        "options": {"pieType": "donut", "legend": {"displayMode": "table", "placement": "right",
                                                   "values": ["percent", "value"]},
                    "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "tooltip": {"mode": "single"}},
        "_w": w, "_h": h,
    }


def heatmap(title: str, histogram: str, match: str = "", w: int = 12, h: int = 8,
            description: str = "") -> dict:
    selector = f"{{$I{',' + match if match else ''}}}"
    return {
        "type": "heatmap", "title": title, "description": description, "datasource": PROM,
        "targets": _targets([target(f"sum by (le) (increase({histogram}_bucket{selector}[{RI}]))",
                                    "{{le}}", fmt="heatmap")]),
        "options": {"calculate": False, "yAxis": {"unit": "s"},
                    "color": {"scheme": "Oranges", "mode": "scheme", "steps": 64},
                    "cellGap": 1, "tooltip": {"mode": "single", "yHistogram": True},
                    "rowsFrame": {"layout": "auto"}},
        "_w": w, "_h": h,
    }


def logs(title: str, expr: str, w: int = 24, h: int = 10, description: str = "") -> dict:
    return {
        "type": "logs", "title": title, "description": description, "datasource": LOKI,
        "targets": [loki_target(expr)],
        "options": {"showTime": True, "wrapLogMessage": True, "prettifyLogMessage": False,
                    "enableLogDetails": True, "dedupStrategy": "none",
                    "sortOrder": "Descending"},
        "_w": w, "_h": h,
    }


# Lines that libraries print straight to stderr (Uvicorn's startup, torch, grpc)
# are not JSON, so they carry no level label; name them instead of "Value".
LEVEL_VOLUME = ('sum by (level) (count_over_time({service="fastapi"} '
                '| label_format level=`{{ if .level }}{{ .level }}{{ else }}unstructured{{ end }}` '
                '[$__auto]))')


def log_volume(title: str, expr: str, w: int = 12, h: int = 8, legend: str = "") -> dict:
    panel = timeseries(title, [], unit="short", w=w, h=h, stack=True, bars=True)
    panel["datasource"] = LOKI
    panel["targets"] = [loki_target(expr, legend=legend)]
    return panel


def traces(title: str, query: str, w: int = 24, h: int = 10, description: str = "") -> dict:
    return {
        "type": "table", "title": title, "description": description, "datasource": TEMPO,
        "targets": [tempo_target(query)],
        "options": {"showHeader": True, "cellHeight": "sm"},
        "fieldConfig": {"defaults": {}, "overrides": []},
        "_w": w, "_h": h,
    }


def text(title: str, content: str, w: int = 24, h: int = 3) -> dict:
    return {"type": "text", "title": title, "options": {"mode": "markdown", "content": content},
            "_w": w, "_h": h}


def row(title: str) -> dict:
    return {"type": "row", "title": title, "collapsed": False, "panels": [], "_w": 24, "_h": 1}


UPDOWN = [{"type": "value", "options": {"0": {"text": "DOWN", "color": "red"},
                                        "1": {"text": "UP", "color": "green"}}}]
OKFAIL = [{"type": "value", "options": {"0": {"text": "FAILING", "color": "red"},
                                        "1": {"text": "OK", "color": "green"}}}]
RED_ABOVE_ZERO = [(None, "green"), (1, "red")]


# ------------------------- dashboards -------------------------

INSTANCE_VAR = {
    "name": "instance", "label": "Instance", "type": "query", "datasource": PROM,
    "query": {"query": "label_values(pagelore_build_info, instance)", "refId": "instance"},
    "definition": "label_values(pagelore_build_info, instance)",
    "refresh": 2, "includeAll": True, "multi": True, "allValue": ".*",
    "current": {"selected": True, "text": ["All"], "value": ["$__all"]}, "sort": 1,
}


def layout(panels: List[dict]) -> List[dict]:
    """Place the panels left to right, wrapping at 24 columns."""
    x = y = row_height = 0
    placed = []
    for index, panel in enumerate(panels, start=1):
        w, h = panel.pop("_w"), panel.pop("_h")
        if panel["type"] == "row" or x + w > 24:
            y += row_height
            x = row_height = 0
        panel["gridPos"] = {"x": x, "y": y, "w": w, "h": h}
        panel["id"] = index
        x += w
        row_height = max(row_height, h)
        if panel["type"] == "row":
            y += h
            x = row_height = 0
        placed.append(panel)
    return placed


def dashboard(uid: str, title: str, description: str, panels: List[dict],
              variables: Optional[List[dict]] = None, refresh: str = "30s",
              time_from: str = "now-3h") -> dict:
    return {
        "uid": uid, "title": title, "description": description,
        "tags": ["pagelore"], "timezone": "browser", "editable": True,
        "graphTooltip": 1, "refresh": refresh, "schemaVersion": 41, "version": 1,
        "time": {"from": time_from, "to": "now"},
        "links": [{"title": "Pagelore", "type": "dashboards", "tags": ["pagelore"],
                   "asDropdown": True, "includeVars": True, "keepTime": True}],
        "templating": {"list": variables if variables is not None else [INSTANCE_VAR]},
        "annotations": {"list": [{
            "builtIn": 1, "datasource": {"type": "grafana", "uid": "-- Grafana --"},
            "enable": True, "hide": True, "iconColor": "rgba(0, 211, 255, 1)",
            "name": "Annotations & Alerts", "type": "dashboard"}]},
        "panels": layout(panels),
    }


def overview() -> dict:
    return dashboard("pagelore-overview", "Pagelore / Overview",
                     "Is Pagelore up, how busy is it, and is anything failing.", [
        row("Service"),
        stat("Pagelore", f'up{{job="pagelore",{I}}}', mappings=UPDOWN, w=3,
             thresholds=[(None, "red"), (1, "green")]),
        stat("Version", target("pagelore_build_info{$I}", "{{version}}"), text_mode="name",
             w=3),
        stat("Uptime", "time() - max(pagelore_start_time_seconds{$I})", unit="s", w=3),
        stat("Postgres (as Pagelore sees it)", "min(pagelore_db_up{$I})", mappings=UPDOWN, w=3,
             thresholds=[(None, "red"), (1, "green")]),
        stat("Health checks failing", "count(pagelore_health_check_ok{$I} == 0) or vector(0)",
             thresholds=RED_ABOVE_ZERO, w=3,
             description="Components /api/v1/health last reported as failing."),
        stat("Requests / s", rate("pagelore_http_requests_total", window="5m"), unit="reqps",
             w=3, graph=True, decimals=2),
        stat("5xx responses", ratio("pagelore_http_requests_total", 'status=~"5.."',
                                    window="5m"),
             unit="percentunit", w=3, thresholds=[(None, "green"), (0.01, "orange"),
                                                  (0.05, "red")]),
        stat("p95 latency", quantile(0.95, "pagelore_http_request_duration_seconds",
                                     window="5m"), unit="s", w=3,
             thresholds=[(None, "green"), (1, "orange"), (5, "red")]),
        row("Work"),
        stat("Searches / s", rate("pagelore_retrieval_requests_total", window="5m"),
             unit="reqps", w=3, graph=True, decimals=2),
        stat("p95 search time", quantile(0.95, "pagelore_retrieval_duration_seconds",
                                         window="5m"), unit="s", w=3,
             thresholds=[(None, "green"), (1, "orange"), (2, "red")]),
        stat("Jobs queued", 'sum(pagelore_jobs{$I,status="queued"}) or vector(0)', w=3,
             thresholds=[(None, "green"), (20, "orange"), (100, "red")]),
        stat("Jobs running", 'sum(pagelore_jobs{$I,status="running"}) or vector(0)', w=3),
        stat("Oldest queued job",
             'max(pagelore_jobs_oldest_age_seconds{$I,status="queued"}) or vector(0)',
             unit="s", w=3, thresholds=[(None, "green"), (300, "orange"), (900, "red")]),
        stat("Documents", 'sum(pagelore_documents{$I,status="indexed"})', w=3,
             description="Indexed documents in all projects."),
        stat("Chunks", 'sum(pagelore_chunks{$I,status="indexed"})', w=3),
        stat("Projects", "max(pagelore_projects{$I})", w=3),
        row("Trends"),
        timeseries("Requests by status", [target(rate("pagelore_http_requests_total", "status"),
                                                 "{{status}}")], unit="reqps", stack=True),
        timeseries("Request latency", [
            target(quantile(0.5, "pagelore_http_request_duration_seconds"), "p50"),
            target(quantile(0.95, "pagelore_http_request_duration_seconds"), "p95",
                   exemplar=True),
            target(quantile(0.99, "pagelore_http_request_duration_seconds"), "p99")],
            unit="s"),
        timeseries("Searches by outcome", [
            target(rate("pagelore_retrieval_requests_total", "outcome"), "{{outcome}}")],
            unit="reqps", stack=True),
        timeseries("Documents ingested", [
            target(rate("pagelore_ingestion_documents_total", "outcome"), "{{outcome}}")],
            unit="ops", stack=True),
        timeseries("Job queue", [
            target('sum by (kind, status) (pagelore_jobs{$I,status=~"queued|running"})',
                   "{{kind}} {{status}}")], stack=True, no_value="No jobs queued or running"),
        timeseries("Errors by component", [
            target(rate("pagelore_http_exceptions_total"), "unhandled exceptions"),
            target(rate("pagelore_embedding_requests_total", match='outcome="error"'),
                   "embedding"),
            target(rate("pagelore_rerank_requests_total", match='outcome="error"'), "reranker"),
            target(rate("pagelore_llm_requests_total", match='outcome="error"'), "LLM"),
            target(rate("pagelore_vectordb_requests_total", match='outcome="error"'),
                   "vector DB"),
            target(rate("pagelore_db_errors_total"), "Postgres"),
            target(rate("pagelore_loader_failures_total"), "loaders"),
            target(rate("pagelore_jobs_finished_total", match='status="failed"'),
                   "failed jobs")], unit="ops", no_value="No errors"),
        row("Monitoring"),
        stat("Scrape targets", target("up", "{{job}}"), mappings=UPDOWN, w=12, h=5,
             thresholds=[(None, "red"), (1, "green")], text_mode="value_and_name",
             description="Every service Prometheus scrapes."),
        log_volume("Pagelore log lines by level", LEVEL_VOLUME, legend="{{level}}", h=5),
    ])


def http() -> dict:
    return dashboard("pagelore-http", "Pagelore / API",
                     "Every HTTP request, by route template, method and status.", [
        timeseries("Requests by route", [
            target(rate("pagelore_http_requests_total", "method, route"),
                   "{{method}} {{route}}")], unit="reqps", legend_table=True, w=24, h=9),
        timeseries("Responses by status", [
            target(rate("pagelore_http_requests_total", "status"), "{{status}}")],
            unit="reqps", stack=True),
        timeseries("Latency (all routes)", [
            target(quantile(0.5, "pagelore_http_request_duration_seconds"), "p50"),
            target(quantile(0.95, "pagelore_http_request_duration_seconds"), "p95",
                   exemplar=True),
            target(quantile(0.99, "pagelore_http_request_duration_seconds"), "p99")],
            unit="s"),
        timeseries("p95 latency by route", [
            target(quantile(0.95, "pagelore_http_request_duration_seconds", "method, route"),
                   "{{method}} {{route}}")], unit="s", legend_table=True, w=24, h=9),
        heatmap("Latency distribution", "pagelore_http_request_duration_seconds"),
        timeseries("Requests in progress", [
            target("sum by (method) (pagelore_http_requests_in_progress{$I})", "{{method}}")]),
        timeseries("Client errors (4xx) by route", [
            target(rate("pagelore_http_requests_total", "route, status", 'status=~"4.."'),
                   "{{status}} {{route}}")], unit="reqps", no_value="No 4xx responses"),
        timeseries("Server errors (5xx) by route", [
            target(rate("pagelore_http_requests_total", "route, status", 'status=~"5.."'),
                   "{{status}} {{route}}")], unit="reqps", no_value="No 5xx responses"),
        table("Requests by route (time range)", target(
            "sort_desc(sum by (method, route) "
            "(increase(pagelore_http_requests_total{$I}[$__range])))", instant=True,
            fmt="table"), value_name="Requests"),
        table("Unhandled exceptions (time range)", target(
            "sort_desc(sum by (route, exception) "
            "(increase(pagelore_http_exceptions_total{$I}[$__range])) > 0)", instant=True,
            fmt="table"), value_name="Count"),
        timeseries("Refused by authentication", [
            target(rate("pagelore_auth_failures_total", "reason"), "{{reason}}")],
            unit="reqps", description="401 and 403 answers of the API key checks.",
            no_value="None refused"),
        logs("Slow and failed requests",
             '{service="fastapi", logger=~"pagelore.(access|http)", level=~"warning|error"}',
             w=12, h=8),
    ])


def retrieval() -> dict:
    stage_avg = (f"sum by (stage) (rate(pagelore_retrieval_stage_duration_seconds_sum{{$I}}[{RI}]))"
                 f" / scalar(clamp_min({rate('pagelore_retrieval_requests_total')}, 1e-9))")
    return dashboard("pagelore-retrieval", "Pagelore / Retrieval",
                     "Searches (POST .../retrieve, MCP search): how many, how fast, and where "
                     "the time goes, stage by stage.", [
        stat("Searches / s", rate("pagelore_retrieval_requests_total", window="5m"),
             unit="reqps", graph=True, decimals=2),
        stat("p50 search time", quantile(0.5, "pagelore_retrieval_duration_seconds",
                                         window="5m"), unit="s"),
        stat("p95 search time", quantile(0.95, "pagelore_retrieval_duration_seconds",
                                         window="5m"), unit="s",
             thresholds=[(None, "green"), (1, "orange"), (2, "red")]),
        stat("Searches with no results",
             ratio("pagelore_retrieval_requests_total", 'outcome="empty"', window="1h"),
             unit="percentunit", thresholds=[(None, "green"), (0.2, "orange"), (0.5, "red")]),
        stat("Failed searches",
             ratio("pagelore_retrieval_requests_total", 'outcome="error"', window="1h"),
             unit="percentunit", thresholds=[(None, "green"), (0.01, "orange"), (0.05, "red")]),
        stat("Results per search", average("pagelore_retrieval_results", window="1h"),
             decimals=1),
        row("Where the time goes"),
        timeseries("Average time per search, by stage", [target(stage_avg, "{{stage}}")],
                   unit="s", stack=True, bars=True, w=12, h=9,
                   description="Each stage's total time divided by the number of searches: "
                               "the stacks add up to the average search."),
        piechart("Share of search time (time range)", target(
            "sum by (stage) (increase(pagelore_retrieval_stage_duration_seconds_sum{$I}"
            "[$__range]))", "{{stage}}", instant=True), unit="s", w=12, h=9),
        timeseries("p95 time by stage", [
            target(quantile(0.95, "pagelore_retrieval_stage_duration_seconds", "stage"),
                   "{{stage}}")], unit="s", legend_table=True, w=24, h=9,
            description="prepare, access (permissions, filters), transform (LLM), embed, "
                        "vector_search, keyword_search, fetch_chunks, rank, graph, parents, "
                        "rerank, select (diversity), assemble."),
        row("Searches"),
        timeseries("Searches by mode and outcome", [
            target(rate("pagelore_retrieval_requests_total", "mode, outcome"),
                   "{{mode}} {{outcome}}")], unit="reqps", stack=True),
        timeseries("Search time by mode", [
            target(quantile(0.5, "pagelore_retrieval_duration_seconds", "mode"),
                   "p50 {{mode}}"),
            target(quantile(0.95, "pagelore_retrieval_duration_seconds", "mode"),
                   "p95 {{mode}}")], unit="s"),
        heatmap("Search time distribution", "pagelore_retrieval_duration_seconds"),
        timeseries("Options used", [
            target(rate("pagelore_retrieval_features_total", "feature"), "{{feature}}")],
            unit="reqps", stack=True),
        timeseries("Results and candidates per search", [
            target(average("pagelore_retrieval_results", "mode"), "results ({{mode}})"),
            target(average("pagelore_retrieval_candidates", "mode"), "candidates ({{mode}})")],
            description="Candidates: hits the indexes returned before ranking."),
        timeseries("Query embedding and reranking", [
            target(quantile(0.95, "pagelore_embedding_duration_seconds", "provider",
                            'input_type="query"'), "embed p95 {{provider}}"),
            target(quantile(0.95, "pagelore_rerank_duration_seconds", "provider"),
                   "rerank p95 {{provider}}")], unit="s"),
        logs("Search log", '{service="fastapi", logger="pagelore.retrieval"}',
             description="One line per search, with its stage timings (timings_ms). The "
                         "query text is logged only with LOG_QUERY_TEXT=true."),
    ])


def ingestion() -> dict:
    stage_avg = (f"sum by (stage) (rate(pagelore_ingestion_stage_duration_seconds_sum{{$I}}[{RI}]))"
                 f" / scalar(clamp_min({rate('pagelore_ingestion_documents_total')}, 1e-9))")
    return dashboard("pagelore-ingestion", "Pagelore / Ingestion & loaders",
                     "Documents read, chunked, embedded and written: per stage and per loader.", [
        stat("Indexed (time range)", 'sum(increase(pagelore_ingestion_documents_total'
             '{$I,outcome="indexed"}[$__range]))', decimals=0),
        stat("Failed (time range)", 'sum(increase(pagelore_ingestion_documents_total'
             '{$I,outcome="failed"}[$__range]))', decimals=0, thresholds=RED_ABOVE_ZERO),
        stat("Failure rate", ratio("pagelore_ingestion_documents_total", 'outcome="failed"',
                                   window="1h"),
             unit="percentunit", thresholds=[(None, "green"), (0.05, "orange"), (0.2, "red")]),
        stat("p95 time per document", quantile(0.95, "pagelore_ingestion_duration_seconds",
                                                window="1h"), unit="s"),
        stat("Chunks per document", average("pagelore_ingestion_chunks", window="1h"),
             decimals=1),
        stat("Documents stored", 'sum(pagelore_documents{$I,status="indexed"})'),
        row("Stages"),
        timeseries("Average time per document, by stage", [target(stage_avg, "{{stage}}")],
                   unit="s", stack=True, bars=True,
                   description="load (extract text), chunk, context (LLM, CHUNK_LLM_CONTEXT), "
                               "embed, write (Postgres and the vector DB)."),
        timeseries("p95 time by stage", [
            target(quantile(0.95, "pagelore_ingestion_stage_duration_seconds", "stage"),
                   "{{stage}}")], unit="s"),
        timeseries("Documents by outcome", [
            target(rate("pagelore_ingestion_documents_total", "outcome"), "{{outcome}}")],
            unit="ops", stack=True),
        timeseries("Time per document", [
            target(quantile(0.5, "pagelore_ingestion_duration_seconds"), "p50"),
            target(quantile(0.95, "pagelore_ingestion_duration_seconds"), "p95")], unit="s"),
        timeseries("Failures by stage and error", [
            target(rate("pagelore_ingestion_failures_total", "stage, error"),
                   "{{stage}}: {{error}}")], unit="ops", no_value="No failures"),
        timeseries("Chunks per document", [
            target(quantile(0.5, "pagelore_ingestion_chunks"), "p50"),
            target(quantile(0.95, "pagelore_ingestion_chunks"), "p95"),
            target(average("pagelore_ingestion_chunks"), "mean")]),
        row("Loaders"),
        timeseries("Files read by loader", [
            target(rate("pagelore_loader_documents_total", "loader, outcome"),
                   "{{loader}} {{outcome}}")], unit="ops", stack=True),
        timeseries("p95 read time by loader", [
            target(quantile(0.95, "pagelore_loader_duration_seconds", "loader"),
                   "{{loader}}")], unit="s"),
        bargauge("Files by type (time range)", target(
            "sort_desc(sum by (extension) (increase(pagelore_loader_documents_total{$I}"
            "[$__range])))", "{{extension}}", instant=True)),
        table("Loader failures (time range)", target(
            "sort_desc(sum by (loader, extension, error) "
            "(increase(pagelore_loader_failures_total{$I}[$__range])) > 0)", instant=True,
            fmt="table"), value_name="Failures"),
        row("Stored"),
        timeseries("Documents by status", [
            target("sum by (status) (pagelore_documents{$I})", "{{status}}")]),
        timeseries("Chunks by document status", [
            target("sum by (status) (pagelore_chunks{$I})", "{{status}}")]),
        logs("Ingestion log", '{service="fastapi", logger=~"pagelore.(ingest|loaders|data|'
                              'sources|chunk_context)"}'),
    ])


def jobs() -> dict:
    return dashboard("pagelore-jobs", "Pagelore / Background jobs",
                     "The Postgres job queue (uploads, text, URLs, S3, sync, reindex, graph "
                     "builds) and this process's workers.", [
        stat("Queued", 'sum(pagelore_jobs{$I,status="queued"}) or vector(0)',
             thresholds=[(None, "green"), (20, "orange"), (100, "red")]),
        stat("Running", 'sum(pagelore_jobs{$I,status="running"}) or vector(0)'),
        stat("Oldest queued", 'max(pagelore_jobs_oldest_age_seconds{$I,status="queued"}) '
             'or vector(0)', unit="s",
             thresholds=[(None, "green"), (300, "orange"), (900, "red")]),
        stat("Worker threads", "sum(pagelore_job_worker_threads{$I})"),
        stat("Failed (last day)", 'sum(pagelore_jobs{$I,status="failed"}) or vector(0)',
             thresholds=RED_ABOVE_ZERO),
        stat("Recovered (time range)", "sum(increase(pagelore_jobs_recovered_total{$I}"
             "[$__range])) or vector(0)", thresholds=[(None, "green"), (1, "orange")],
             description="Jobs whose worker died (no heartbeat): requeued or failed."),
        timeseries("Queue by kind", [
            target('sum by (kind, status) (pagelore_jobs{$I,status=~"queued|running"})',
                   "{{kind}} {{status}}")], stack=True, no_value="No jobs queued or running"),
        timeseries("Oldest job", [
            target('max by (kind, status) (pagelore_jobs_oldest_age_seconds{$I})',
                   "{{kind}} {{status}}")], unit="s",
            description="Queued: since it was queued. Running: since it started.",
            no_value="No jobs queued or running"),
        timeseries("Jobs started and ended", [
            target(rate("pagelore_jobs_started_total", "kind"), "started {{kind}}"),
            target(rate("pagelore_jobs_finished_total", "kind, status"),
                   "{{status}} {{kind}}")], unit="ops"),
        timeseries("Running in this process", [
            target("sum by (kind) (pagelore_jobs_running{$I})", "{{kind}}")], stack=True),
        timeseries("Run time by kind", [
            target(quantile(0.5, "pagelore_job_duration_seconds", "kind"), "p50 {{kind}}"),
            target(quantile(0.95, "pagelore_job_duration_seconds", "kind"), "p95 {{kind}}")],
            unit="s"),
        timeseries("Time waiting in the queue", [
            target(quantile(0.95, "pagelore_job_queue_wait_seconds", "kind"), "p95 {{kind}}")],
            unit="s"),
        timeseries("Finished in the last day", [
            target('sum by (kind, status) (pagelore_jobs{$I,status=~"succeeded|failed|'
                   'cancelled"})', "{{kind}} {{status}}")], stack=True),
        timeseries("Recovered after a worker died", [
            target(rate("pagelore_jobs_recovered_total", "status"), "{{status}}")],
            unit="ops", no_value="None"),
        logs("Job log", '{service="fastapi", logger="pagelore.jobs"}'),
    ])


def providers() -> dict:
    return dashboard("pagelore-providers", "Pagelore / Embeddings & reranker",
                     "Calls to the embedding model and the reranker.", [
        row("Embeddings"),
        timeseries("Embedding calls", [
            target(rate("pagelore_embedding_requests_total", "provider, model, input_type, "
                        "outcome"), "{{model}} {{input_type}} {{outcome}}")], unit="ops"),
        timeseries("Embedding time", [
            target(quantile(0.5, "pagelore_embedding_duration_seconds", "model, input_type"),
                   "p50 {{model}} {{input_type}}"),
            target(quantile(0.95, "pagelore_embedding_duration_seconds", "model, input_type"),
                   "p95 {{model}} {{input_type}}")], unit="s"),
        timeseries("Texts embedded", [
            target(rate("pagelore_embedding_texts_total", "model, input_type"),
                   "{{model}} {{input_type}}")], unit="ops", stack=True),
        timeseries("Texts per call and errors", [
            target(f"{rate('pagelore_embedding_texts_total', 'model')} / "
                   f"{rate('pagelore_embedding_requests_total', 'model')}",
                   "texts per call {{model}}"),
            target(ratio("pagelore_embedding_requests_total", 'outcome="error"', "model"),
                   "error share {{model}}")]),
        row("Reranker"),
        timeseries("Rerank calls", [
            target(rate("pagelore_rerank_requests_total", "provider, model, outcome"),
                   "{{model}} {{outcome}}")], unit="ops"),
        timeseries("Rerank time", [
            target(quantile(0.5, "pagelore_rerank_duration_seconds", "model"), "p50 {{model}}"),
            target(quantile(0.95, "pagelore_rerank_duration_seconds", "model"),
                   "p95 {{model}}")], unit="s"),
        timeseries("Documents scored", [
            target(rate("pagelore_rerank_documents_total", "model"), "{{model}}")],
            unit="ops"),
        timeseries("Rerank errors", [
            target(ratio("pagelore_rerank_requests_total", 'outcome="error"', "model"),
                   "{{model}}")], unit="percentunit", no_value="No errors"),
        logs("Provider log", '{service="fastapi", logger=~"pagelore.(embedding|rerank)"}',
             description="Each call is logged at DEBUG (LOG_LEVEL=DEBUG); failures at "
                         "WARNING or above."),
    ])


def llm() -> dict:
    return dashboard("pagelore-llm", "Pagelore / LLM",
                     "LLM calls by purpose: query_transform, chunk_context, graph, evaluation, "
                     "check.", [
        stat("Calls / min", f"60 * {rate('pagelore_llm_requests_total', window='5m')}",
             decimals=1, graph=True),
        stat("p95 call time", quantile(0.95, "pagelore_llm_duration_seconds", window="5m"),
             unit="s"),
        stat("Failed calls", ratio("pagelore_llm_requests_total", 'outcome="error"',
                                   window="1h"),
             unit="percentunit", thresholds=[(None, "green"), (0.02, "orange"), (0.1, "red")]),
        stat("Input tokens (time range)", 'sum(increase(pagelore_llm_tokens_total'
             '{$I,direction="input"}[$__range]))', decimals=0),
        stat("Output tokens (time range)", 'sum(increase(pagelore_llm_tokens_total'
             '{$I,direction="output"}[$__range]))', decimals=0),
        stat("Model", target("pagelore_build_info{$I}", "{{llm}}"), text_mode="name"),
        timeseries("Calls by purpose", [
            target(rate("pagelore_llm_requests_total", "purpose, outcome"),
                   "{{purpose}} {{outcome}}")], unit="ops", stack=True),
        timeseries("Call time by purpose", [
            target(quantile(0.5, "pagelore_llm_duration_seconds", "purpose"),
                   "p50 {{purpose}}"),
            target(quantile(0.95, "pagelore_llm_duration_seconds", "purpose"),
                   "p95 {{purpose}}")], unit="s"),
        timeseries("Tokens / s", [
            target(rate("pagelore_llm_tokens_total", "direction"), "{{direction}}")],
            stack=True),
        bargauge("Tokens by purpose (time range)", target(
            "sort_desc(sum by (purpose, direction) (increase(pagelore_llm_tokens_total{$I}"
            "[$__range])))", "{{purpose}} {{direction}}", instant=True)),
        timeseries("Tokens per call", [
            target(rate("pagelore_llm_tokens_total", "purpose", f'direction="{direction}"')
                   + " / " + rate("pagelore_llm_requests_total", "purpose"),
                   direction + " {{purpose}}") for direction in ("input", "output")]),
        timeseries("Failed calls by model", [
            target(rate("pagelore_llm_requests_total", "provider, model",
                        'outcome="error"'), "{{provider}} {{model}}")], unit="ops",
                        no_value="No failures"),
        logs("LLM log", '{service="fastapi", logger=~"pagelore.(llm|chunk_context|evaluation)"}'),
    ])


def vectordb() -> dict:
    return dashboard("pagelore-vectordb", "Pagelore / Vector DB & Qdrant",
                     "Vector DB operations as Pagelore times them, and Qdrant's own metrics.", [
        row("Pagelore's calls"),
        timeseries("Operations", [
            target(rate("pagelore_vectordb_requests_total", "backend, operation, outcome"),
                   "{{operation}} {{outcome}}")], unit="ops", legend_table=True),
        timeseries("p95 time by operation", [
            target(quantile(0.95, "pagelore_vectordb_duration_seconds", "operation"),
                   "{{operation}}")], unit="s", legend_table=True),
        timeseries("Search time", [
            target(quantile(0.5, "pagelore_vectordb_duration_seconds",
                            match='operation="search_by_vector"'), "p50"),
            target(quantile(0.95, "pagelore_vectordb_duration_seconds",
                            match='operation="search_by_vector"'), "p95"),
            target(quantile(0.99, "pagelore_vectordb_duration_seconds",
                            match='operation="search_by_vector"'), "p99")], unit="s"),
        timeseries("Failed operations", [
            target(rate("pagelore_vectordb_requests_total", "operation",
                        'outcome="error"'), "{{operation}}")], unit="ops", no_value="No failures"),
        row("Qdrant"),
        stat("Qdrant", 'up{job="qdrant"}', mappings=UPDOWN,
             thresholds=[(None, "red"), (1, "green")]),
        stat("Version", target('app_info{job="qdrant"}', "{{version}}"), text_mode="name"),
        stat("Collections", 'max(collections_total{job="qdrant"})'),
        stat("Vectors", 'sum(collections_vector_total{job="qdrant"})'),
        stat("Resident memory", 'max(memory_resident_bytes{job="qdrant"})', unit="bytes"),
        stat("Optimizations running",
             'sum(collection_running_optimizations{job="qdrant"}) or vector(0)'),
        timeseries("REST requests", [
            target('sum by (endpoint, status) (rate(rest_responses_total{job="qdrant"}'
                   f'[{RI}]))', "{{status}} {{endpoint}}")], unit="reqps", legend_table=True),
        timeseries("REST p95 time", [
            target('histogram_quantile(0.95, sum by (le, endpoint) '
                   f'(rate(rest_responses_duration_seconds_bucket{{job="qdrant"}}[{RI}])))',
                   "{{endpoint}}")], unit="s", legend_table=True),
        timeseries("gRPC requests", [
            target(f'sum by (endpoint) (rate(grpc_responses_total{{job="qdrant"}}[{RI}]))',
                   "{{endpoint}}")], unit="reqps"),
        timeseries("Points by collection", [
            target('sum by (collection) (collection_points{job="qdrant"})',
                   "{{collection}}")]),
        timeseries("Memory", [
            target('memory_resident_bytes{job="qdrant"}', "resident"),
            target('memory_allocated_bytes{job="qdrant"}', "allocated")], unit="bytes"),
        timeseries("Threads and files", [
            target('process_threads{job="qdrant"}', "threads"),
            target('process_open_fds{job="qdrant"}', "open files"),
            target('process_open_mmaps{job="qdrant"}', "mmaps")]),
        logs("Qdrant log", '{service="qdrant"}', h=8),
    ])


def postgres() -> dict:
    db = 'datname=~"$database"'
    return dashboard("pagelore-postgres", "Pagelore / Postgres",
                     "The metadata DB: Pagelore's queries and pool, and the server "
                     "(postgres-exporter).", [
        row("Pagelore's queries"),
        stat("Reachable", "min(pagelore_db_up{$I})", mappings=UPDOWN,
             thresholds=[(None, "red"), (1, "green")]),
        stat("Queries / s", rate("pagelore_db_query_duration_seconds_count", window="5m"),
             unit="ops", graph=True),
        stat("p95 query time", quantile(0.95, "pagelore_db_query_duration_seconds",
                                        window="5m"), unit="s"),
        stat("Errors (time range)", "sum(increase(pagelore_db_errors_total{$I}[$__range])) "
             "or vector(0)", thresholds=RED_ABOVE_ZERO),
        stat("Pool in use", 'sum(pagelore_db_pool_connections{$I,state="checked_out"})'),
        stat("Pool size", 'sum(pagelore_db_pool_connections{$I,state="size"})'),
        timeseries("Statements by type", [
            target(rate("pagelore_db_query_duration_seconds_count", "operation"),
                   "{{operation}}")], unit="ops", stack=True),
        timeseries("p95 statement time by type", [
            target(quantile(0.95, "pagelore_db_query_duration_seconds", "operation"),
                   "{{operation}}")], unit="s"),
        timeseries("Connection pool", [
            target("sum by (state) (pagelore_db_pool_connections{$I})", "{{state}}")]),
        timeseries("Errors by type", [
            target(rate("pagelore_db_errors_total", "error"), "{{error}}")], unit="ops",
            no_value="No errors"),
        row("Server"),
        stat("Postgres", 'pg_up{job="postgres"}', mappings=UPDOWN,
             thresholds=[(None, "red"), (1, "green")]),
        stat("Connections", f'sum(pg_stat_activity_count{{job="postgres",{db}}})'),
        stat("Max connections", 'max(pg_settings_max_connections{job="postgres"})'),
        stat("Database size", f'sum(pg_database_size_bytes{{job="postgres",{db}}})',
             unit="bytes"),
        stat("Cache hit ratio",
             f'sum(rate(pg_stat_database_blks_hit{{job="postgres",{db}}}[5m])) / '
             f'clamp_min(sum(rate(pg_stat_database_blks_hit{{job="postgres",{db}}}[5m])) + '
             f'sum(rate(pg_stat_database_blks_read{{job="postgres",{db}}}[5m])), 1e-9)',
             unit="percentunit", thresholds=[(None, "red"), (0.9, "orange"), (0.99, "green")]),
        stat("Deadlocks (time range)",
             f'sum(increase(pg_stat_database_deadlocks{{job="postgres",{db}}}[$__range]))',
             thresholds=RED_ABOVE_ZERO),
        timeseries("Connections by state", [
            target(f'sum by (state) (pg_stat_activity_count{{job="postgres",{db}}})',
                   "{{state}}")], stack=True),
        timeseries("Transactions", [
            target(f'sum(rate(pg_stat_database_xact_commit{{job="postgres",{db}}}[{RI}]))',
                   "commits"),
            target(f'sum(rate(pg_stat_database_xact_rollback{{job="postgres",{db}}}[{RI}]))',
                   "rollbacks")], unit="ops"),
        timeseries("Rows", [
            target(f'sum(rate(pg_stat_database_tup_{kind}{{job="postgres",{db}}}[{RI}]))',
                   kind) for kind in ("fetched", "returned", "inserted", "updated",
                                      "deleted")], unit="ops"),
        timeseries("Locks by mode", [
            target(f'sum by (mode) (pg_locks_count{{job="postgres",{db}}})', "{{mode}}")]),
        table("Largest tables (live rows)", target(
            'topk(15, sum by (relname) (pg_stat_user_tables_n_live_tup{job="postgres"}))',
            instant=True, fmt="table"), value_name="Rows"),
        table("Sequential scans (time range)", target(
            'topk(15, sum by (relname) (increase(pg_stat_user_tables_seq_scan{job="postgres"}'
            '[$__range])))', instant=True, fmt="table"), value_name="Seq scans",
            description="Tables read without an index, most often first."),
        logs("Postgres log", '{service="postgres"}', h=8),
    ], variables=[INSTANCE_VAR, {
        "name": "database", "label": "Database", "type": "query", "datasource": PROM,
        "query": {"query": 'label_values(pg_database_size_bytes{job="postgres"}, datname)',
                  "refId": "database"},
        "definition": 'label_values(pg_database_size_bytes{job="postgres"}, datname)',
        "refresh": 2, "includeAll": True, "multi": True, "allValue": ".*",
        "current": {"selected": True, "text": ["All"], "value": ["$__all"]}, "sort": 1}])


def graph() -> dict:
    return dashboard("pagelore-graph", "Pagelore / Knowledge graph",
                     "Graph builds (entity and relation extraction) and graph-ranked searches.", [
        stat("Chunks extracted (time range)", 'sum(increase(pagelore_graph_chunks_total'
             '{$I,outcome="extracted"}[$__range]))', decimals=0),
        stat("Chunks failed (time range)", 'sum(increase(pagelore_graph_chunks_total'
             '{$I,outcome="failed"}[$__range])) or vector(0)', decimals=0,
             thresholds=RED_ABOVE_ZERO),
        stat("Entities (time range)", 'sum(increase(pagelore_graph_extracted_total'
             '{$I,kind="entity"}[$__range]))', decimals=0),
        stat("Relations (time range)", 'sum(increase(pagelore_graph_extracted_total'
             '{$I,kind="relation"}[$__range]))', decimals=0),
        stat("Builds running", 'sum(pagelore_jobs{$I,kind="graph",status="running"}) '
             'or vector(0)'),
        stat("Builds queued", 'sum(pagelore_jobs{$I,kind="graph",status="queued"}) '
             'or vector(0)'),
        timeseries("Chunks by outcome", [
            target(rate("pagelore_graph_chunks_total", "extractor, outcome"),
                   "{{extractor}} {{outcome}}")], unit="ops", stack=True),
        timeseries("Batch time", [
            target(quantile(0.5, "pagelore_graph_extraction_duration_seconds", "extractor"),
                   "p50 {{extractor}}"),
            target(quantile(0.95, "pagelore_graph_extraction_duration_seconds", "extractor"),
                   "p95 {{extractor}}")], unit="s"),
        timeseries("Entities and relations found", [
            target(rate("pagelore_graph_extracted_total", "kind"), "{{kind}}")],
            unit="ops", stack=True),
        timeseries("LLM tokens of graph builds", [
            target(rate("pagelore_llm_tokens_total", "direction", 'purpose="graph"'),
                   "{{direction}}")], stack=True),
        timeseries("Graph builds", [
            target(rate("pagelore_jobs_finished_total", "status", 'kind="graph"'),
                   "{{status}}"),
            target(quantile(0.95, "pagelore_job_duration_seconds", match='kind="graph"'),
                   "p95 run time (s)")]),
        timeseries("Graph ranking in searches", [
            target(quantile(0.95, "pagelore_retrieval_stage_duration_seconds",
                            match='stage="graph"'), "p95 graph stage (s)"),
            target(rate("pagelore_retrieval_features_total", match='feature="graph"'),
                   "searches using the graph / s")]),
        logs("Graph log", '{service="fastapi", logger="pagelore.graph"}'),
    ])


def mcp_auth() -> dict:
    return dashboard("pagelore-mcp-auth", "Pagelore / MCP & authentication",
                     "The MCP server's tools, and requests refused by the API key checks.", [
        row("MCP"),
        timeseries("Tool calls", [
            target(rate("pagelore_mcp_tool_calls_total", "tool, outcome"),
                   "{{tool}} {{outcome}}")], unit="ops", stack=True),
        timeseries("Tool time", [
            target(quantile(0.5, "pagelore_mcp_tool_duration_seconds", "tool"), "p50 {{tool}}"),
            target(quantile(0.95, "pagelore_mcp_tool_duration_seconds", "tool"),
                   "p95 {{tool}}")], unit="s"),
        bargauge("Calls by tool (time range)", target(
            "sort_desc(sum by (tool) (increase(pagelore_mcp_tool_calls_total{$I}[$__range])))",
            "{{tool}}", instant=True)),
        timeseries("Failed tool calls", [
            target(ratio("pagelore_mcp_tool_calls_total", 'outcome="error"', "tool"),
                   "{{tool}}")], unit="percentunit"),
        row("Authentication"),
        timeseries("Refused requests by reason", [
            target(rate("pagelore_auth_failures_total", "reason"), "{{reason}}")],
            unit="reqps", stack=True,
            description="missing_key, invalid_key (401); insufficient_scope, project_denied, "
                        "user_key_denied (403).", no_value="None refused"),
        bargauge("Refused (time range)", target(
            "sort_desc(sum by (reason) (increase(pagelore_auth_failures_total{$I}[$__range])))",
            "{{reason}}", instant=True)),
        logs("MCP and auth log", '{service="fastapi", logger=~"pagelore.(mcp|auth)"}'),
    ])


def logs_dashboard() -> dict:
    # Loki needs one matcher that can't match empty: project (set by Alloy).
    selector = '{project="pagelore", service=~"$service"}'
    filters = ('| level=~"$level" | logger=~"$logger" | request_id=~"${request_id}.*" '
               '| trace_id=~"${trace_id}.*" |~ "(?i)$search"')
    loki_var = {"type": "loki", "uid": "loki"}

    def label_var(name, label, query):
        return {"name": name, "label": label, "type": "query", "datasource": loki_var,
                "query": {"type": 1, "label": query, "stream": "", "refId": name},
                "definition": f"label_values({query})", "refresh": 2, "includeAll": True,
                "multi": True, "allValue": ".*", "sort": 1,
                "current": {"selected": True, "text": ["All"], "value": ["$__all"]}}

    def textbox(name, label):
        return {"name": name, "label": label, "type": "textbox", "query": "",
                "current": {"text": "", "value": ""}}

    return dashboard("pagelore-logs", "Pagelore / Logs",
                     "Logs of every container of the Compose project, from Loki. Pagelore's "
                     "lines carry level, logger, request_id, trace_id and job_id with "
                     "LOG_FORMAT=json.", [
        log_volume("Log lines by service", f'sum by (service) (count_over_time({selector} '
                   f'{filters} [$__auto]))', legend="{{service}}"),
        log_volume("Pagelore log lines by level", LEVEL_VOLUME, legend="{{level}}"),
        logs("Logs", f"{selector} {filters}", h=16,
             description="Filter with the variables above; a line's trace_id opens its "
                         "trace in Tempo."),
        logs("Errors and warnings", '{service="fastapi", level=~"error|critical|warning"}',
             w=12, h=10),
        logs("Slow requests", '{service="fastapi", logger="pagelore.access"} |= "(slow)"',
             w=12, h=10),
    ], variables=[label_var("service", "Service", "service"),
                  label_var("level", "Level", "level"),
                  label_var("logger", "Logger", "logger"),
                  textbox("search", "Search"), textbox("request_id", "Request ID"),
                  textbox("trace_id", "Trace ID")], refresh="10s", time_from="now-1h")


def traces_dashboard() -> dict:
    service = 'service="pagelore"'
    return dashboard("pagelore-traces", "Pagelore / Traces",
                     "Traces from Tempo (TRACING_ENABLED=true): recent, slow and failed "
                     "requests, and span metrics from Tempo's metrics generator.", [
        text("Traces", "Each request is a trace: its route, the search stages "
             "(`retrieval.embed`, `retrieval.vector_search`, ...), embedding, reranking, LLM, "
             "vector DB and SQL calls. Background jobs are traces of their own (`job.run`). "
             "Open one from the tables below, from a log line's trace_id, or from an "
             "exemplar on a latency panel.", h=3),
        traces("Slow requests (over 1s)",
               '{resource.service.name="pagelore" && kind=server && duration > 1s}', w=12),
        traces("Failed requests and jobs",
               '{resource.service.name="pagelore" && status=error}', w=12),
        traces("Recent searches", '{resource.service.name="pagelore" && name="retrieval"}',
               w=12),
        traces("Recent jobs", '{resource.service.name="pagelore" && name="job.run"}', w=12),
        timeseries("Spans / s by name (span metrics)", [
            target(f'sum by (span_name) (rate(traces_spanmetrics_calls_total{{{service}}}'
                   f'[{RI}]))', "{{span_name}}")], unit="ops", legend_table=True, w=24, h=9),
        timeseries("p95 span time by name (span metrics)", [
            target(f'histogram_quantile(0.95, sum by (le, span_name) '
                   f'(rate(traces_spanmetrics_latency_bucket{{{service}}}[{RI}])))',
                   "{{span_name}}")], unit="s", legend_table=True, w=24, h=9),
        timeseries("Failed spans by name", [
            target(f'sum by (span_name) (rate(traces_spanmetrics_calls_total{{{service},'
                   f'status_code="STATUS_CODE_ERROR"}}[{RI}]))', "{{span_name}}")], unit="ops"),
        {"type": "nodeGraph", "title": "Service graph", "datasource": TEMPO,
         "targets": [{"datasource": TEMPO, "queryType": "serviceMap", "refId": "A"}],
         "options": {}, "_w": 12, "_h": 8},
    ], variables=[], time_from="now-1h")


DASHBOARDS = {
    "overview": overview, "http": http, "retrieval": retrieval, "ingestion": ingestion,
    "jobs": jobs, "providers": providers, "llm": llm, "vectordb": vectordb,
    "postgres": postgres, "graph": graph, "mcp-auth": mcp_auth, "logs": logs_dashboard,
    "traces": traces_dashboard,
}


def build() -> Dict[str, dict]:
    return {name: make() for name, make in DASHBOARDS.items()}


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    built = build()
    for old in OUT.glob("*.json"):
        if old.stem not in built:
            old.unlink()
    for name, board in built.items():
        (OUT / f"{name}.json").write_text(json.dumps(board, indent=2, ensure_ascii=False)
                                          + "\n")
    print(f"Wrote {len(built)} dashboards to {OUT}")


if __name__ == "__main__":
    main()
