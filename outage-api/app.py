import os
import json
from datetime import datetime, timezone
from decimal import Decimal
from flask import Flask, jsonify, request as flask_request
from flask_cors import CORS
import psycopg2
import psycopg2.extras

app = Flask(__name__)
CORS(app, origins=os.environ.get("ALLOWED_ORIGINS", "http://localhost:3000").split(","))


def get_db():
    return psycopg2.connect(
        host=os.environ.get("DB_HOST", "postgres"),
        port=int(os.environ.get("DB_PORT", 5432)),
        dbname=os.environ.get("DB_NAME", "poweroutage"),
        user=os.environ.get("DB_USER", "grafana"),
        password=os.environ.get("DB_PASSWORD", ""),
    )


def serialize(obj):
    """JSON-serialize datetimes and Decimals."""
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return float(obj)
    raise TypeError(f"Type {type(obj)} not serializable")


def _json_response(data, status=200):
    return app.response_class(
        response=json.dumps(data, default=serialize),
        mimetype="application/json",
        status=status,
    )


def _latest_ts(cur):
    """Get most recent outage_runs timestamp. Returns None if no data."""
    cur.execute("SELECT ts FROM outage_runs ORDER BY ts DESC LIMIT 1")
    row = cur.fetchone()
    return row["ts"] if row else None


# ---------------------------------------------------------------------------
# /api/outages/latest  — most recent state-level snapshot + cost headline
# ---------------------------------------------------------------------------
@app.route("/api/outages/latest")
def latest_outages():
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            latest_ts = _latest_ts(cur)
            if not latest_ts:
                return jsonify({"error": "No data yet"}), 404

            # State outages
            cur.execute("""
                SELECT
                    state,
                    customers_out,
                    customers_served_reported,
                    customers_served_from_counties,
                    county_served_completeness_percent,
                    county_rows_total,
                    CASE
                        WHEN customers_served_reported > 0
                        THEN ROUND(
                            (customers_out::numeric / customers_served_reported) * 100, 4
                        )
                        ELSE NULL
                    END AS pct_out
                FROM state_outages
                WHERE ts = %s
                ORDER BY customers_out DESC NULLS LAST
            """, (latest_ts,))
            states = [dict(r) for r in cur.fetchall()]

            # National totals
            cur.execute("""
                SELECT
                    total_customers_out,
                    total_customers_served,
                    clients_total,
                    clients_ok,
                    clients_failed,
                    run_started_at,
                    run_finished_at,
                    duration_seconds
                FROM outage_runs
                WHERE ts = %s
            """, (latest_ts,))
            national = dict(cur.fetchone() or {})

            # Cost headline (latest cost run, may not match outage ts exactly)
            cur.execute("""
                SELECT
                    ts AS cost_ts,
                    customers_out_sum,
                    customers_served_sum_used,
                    ice_cost_rate_usd_per_hour,
                    ice_cost_usd_per_day_if_persistent,
                    poet_gdp_loss_rate_usd_per_hour,
                    poet_gdp_loss_usd_total_outage,
                    summary_json->'totals'->>'recommended_primary_metric' AS cost_metric,
                    (summary_json->'totals'->>'recommended_primary_value_usd')::double precision AS cost_usd,
                    summary_json->'totals'->'recommended_primary_range_usd' AS cost_range
                FROM outage_cost_runs
                ORDER BY ts DESC LIMIT 1
            """)
            cost_row = cur.fetchone()
            costs = dict(cost_row) if cost_row else None

        return _json_response({
            "ts": latest_ts,
            "national": national,
            "costs": costs,
            "states": states,
        })
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# /api/outages/stats  — pipeline health, backend breakdown
# ---------------------------------------------------------------------------
@app.route("/api/outages/stats")
def outage_stats():
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT
                    ts, clients_total, clients_ok, clients_failed,
                    duration_seconds, total_customers_out, total_customers_served
                FROM outage_runs
                ORDER BY ts DESC LIMIT 1
            """)
            run = cur.fetchone()
            if not run:
                return jsonify({"error": "No data yet"}), 404
            latest_ts = run["ts"]

            # Backend breakdown
            cur.execute("""
                SELECT
                    backend,
                    COUNT(*)                             AS client_count,
                    COUNT(*) FILTER (WHERE error IS NULL) AS clients_ok,
                    COALESCE(SUM(customers_out), 0)      AS customers_out,
                    COALESCE(SUM(customers_served), 0)   AS customers_served
                FROM client_outages
                WHERE ts = %s
                GROUP BY backend
                ORDER BY client_count DESC
            """, (latest_ts,))
            backends = [dict(r) for r in cur.fetchall()]

            # States with data
            cur.execute("""
                SELECT COUNT(DISTINCT state) AS states_with_outage_data
                FROM state_outages
                WHERE ts = %s
            """, (latest_ts,))
            state_count = cur.fetchone()

            # National served
            cur.execute("""
                SELECT
                    COALESCE(SUM(customers_served_reported), 0) AS national_served,
                    COUNT(*) AS states_tracked
                FROM state_outages
                WHERE ts = %s
            """, (latest_ts,))
            served_row = cur.fetchone() or {}

        return _json_response({
            "ts": latest_ts,
            "pipeline": {
                "clients_total": run.get("clients_total"),
                "clients_ok": run.get("clients_ok"),
                "clients_failed": run.get("clients_failed"),
                "duration_seconds": run.get("duration_seconds"),
            },
            "national": {
                "customers_out": run.get("total_customers_out"),
                "customers_served": served_row.get("national_served", 0),
                "states_tracked": served_row.get("states_tracked", 0),
            },
            "backends": backends,
            "states_with_data": state_count.get("states_with_outage_data", 0) if state_count else 0,
        })
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# /api/outages/counties/<state>  — county breakdown with cost data
# ---------------------------------------------------------------------------
@app.route("/api/outages/counties/<state>")
def county_outages(state):
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            latest_ts = _latest_ts(cur)
            if not latest_ts:
                return jsonify({"error": "No data yet"}), 404

            cur.execute("""
                SELECT
                    co.county,
                    co.customers_out,
                    co.customers_served_from_counties,
                    cc.county_fips,
                    cc.affected_frac,
                    cc.customers_served_used,
                    cc.ice_weighted_usd_per_customer_hour,
                    cc.ice_cost_rate_usd_per_hour,
                    cc.ice_cost_usd_per_day_if_persistent,
                    cc.gdp_annual_usd,
                    cc.gdp_loss_rate_usd_per_hour,
                    cc.gdp_loss_usd_per_day_if_persistent,
                    cc.gdp_loss_usd_total_outage,
                    (cc.row_json->'recommended'->>'primary_value_usd')::double precision
                        AS cost_usd,
                    cc.row_json->'recommended'->>'primary_metric'
                        AS cost_metric,
                    cc.row_json->'recommended'->'hybrid_residential_plus_macro_usd'
                        AS cost_range,
                    CASE
                        WHEN co.customers_served_from_counties > 0
                        THEN ROUND(
                            (co.customers_out::numeric / co.customers_served_from_counties) * 100, 4
                        )
                        ELSE NULL
                    END AS pct_out
                FROM county_outages co
                LEFT JOIN county_costs cc
                    ON cc.ts = co.ts
                    AND cc.state = co.state
                    AND cc.county_norm = co.county
                WHERE co.ts = %s
                  AND LOWER(co.state) = LOWER(%s)
                ORDER BY co.customers_out DESC NULLS LAST
            """, (latest_ts, state))
            counties = [dict(r) for r in cur.fetchall()]

        return _json_response({
            "ts": latest_ts,
            "state": state,
            "counties": counties,
        })
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# /api/outages/costs/latest  — full national cost summary
# ---------------------------------------------------------------------------
@app.route("/api/outages/costs/latest")
def latest_costs():
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT
                    ts,
                    schema_version,
                    gdp_year_used,
                    population_year,
                    outage_duration_days,
                    customers_out_sum,
                    customers_served_sum_used,
                    ice_cost_rate_usd_per_hour,
                    ice_cost_usd_per_day_if_persistent,
                    poet_gdp_loss_rate_usd_per_hour,
                    poet_gdp_loss_usd_per_day_avg,
                    poet_gdp_loss_usd_total_outage,
                    summary_json->'totals' AS totals,
                    summary_json->'params' AS params,
                    summary_json->'state_totals' AS state_totals
                FROM outage_cost_runs
                ORDER BY ts DESC LIMIT 1
            """)
            row = cur.fetchone()
            if not row:
                return jsonify({"error": "No cost data yet"}), 404

        return _json_response(dict(row))
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# /api/outages/costs/counties/<state>  — per-county cost breakdown
# ---------------------------------------------------------------------------
@app.route("/api/outages/costs/counties/<state>")
def county_costs_by_state(state):
    conn = get_db()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            # Use latest cost run ts
            cur.execute("SELECT ts FROM outage_cost_runs ORDER BY ts DESC LIMIT 1")
            row = cur.fetchone()
            if not row:
                return jsonify({"error": "No cost data yet"}), 404
            cost_ts = row["ts"]

            cur.execute("""
                SELECT
                    county_norm,
                    county_raw,
                    county_fips,
                    customers_out,
                    customers_served_used,
                    affected_frac,
                    ice_weighted_usd_per_customer_hour,
                    ice_cost_rate_usd_per_hour,
                    ice_cost_usd_per_day_if_persistent,
                    gdp_annual_usd,
                    gdp_loss_rate_usd_per_hour,
                    gdp_loss_usd_per_day_if_persistent,
                    gdp_loss_usd_total_outage,
                    (row_json->'recommended'->>'primary_value_usd')::double precision
                        AS cost_usd,
                    row_json->'recommended'->>'primary_metric'
                        AS cost_metric,
                    row_json->'recommended'->'hybrid_residential_plus_macro_usd'
                        AS cost_range,
                    row_json->'ice' AS ice_detail,
                    row_json->'poet_transfer' AS poet_detail,
                    flags
                FROM county_costs
                WHERE ts = %s
                  AND LOWER(state) = LOWER(%s)
                ORDER BY customers_out DESC NULLS LAST
            """, (cost_ts, state))
            counties = [dict(r) for r in cur.fetchall()]

        return _json_response({
            "ts": cost_ts,
            "state": state,
            "counties": counties,
        })
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# /api/outages/costs/history?days=7  — national cost time series
# ---------------------------------------------------------------------------
@app.route("/api/outages/costs/history")
def cost_history():
    days = min(int(flask_request.args.get("days", 7)), 90)

    conn = get_db()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT
                    ts,
                    customers_out_sum,
                    ice_cost_rate_usd_per_hour,
                    ice_cost_usd_per_day_if_persistent,
                    poet_gdp_loss_rate_usd_per_hour,
                    poet_gdp_loss_usd_total_outage,
                    (summary_json->'totals'->>'recommended_primary_value_usd')::double precision
                        AS cost_usd
                FROM outage_cost_runs
                WHERE ts >= NOW() - INTERVAL '1 day' * %s
                ORDER BY ts ASC
            """, (days,))
            rows = [dict(r) for r in cur.fetchall()]

        return _json_response({"days": days, "runs": rows})
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# /api/outages/history?days=7  — national outage time series
# ---------------------------------------------------------------------------
@app.route("/api/outages/history")
def outage_history():
    days = min(int(flask_request.args.get("days", 7)), 90)

    conn = get_db()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT
                    ts,
                    total_customers_out,
                    total_customers_served,
                    CASE
                        WHEN total_customers_served > 0
                        THEN ROUND(
                            (total_customers_out::numeric / total_customers_served) * 100, 4
                        )
                        ELSE NULL
                    END AS pct_out
                FROM outage_runs
                WHERE ts >= NOW() - INTERVAL '1 day' * %s
                ORDER BY ts ASC
            """, (days,))
            runs = [dict(r) for r in cur.fetchall()]

        return _json_response({"days": days, "runs": runs})
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# /api/outages/history/<state>  — per-state outage time series
# ---------------------------------------------------------------------------
@app.route("/api/outages/history/<state>")
def state_history(state):
    days = min(int(flask_request.args.get("days", 7)), 90)

    conn = get_db()
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""
                SELECT
                    ts,
                    customers_out,
                    customers_served_reported,
                    CASE
                        WHEN customers_served_reported > 0
                        THEN ROUND(
                            (customers_out::numeric / customers_served_reported) * 100, 4
                        )
                        ELSE NULL
                    END AS pct_out
                FROM state_outages
                WHERE LOWER(state) = LOWER(%s)
                  AND ts >= NOW() - INTERVAL '1 day' * %s
                ORDER BY ts ASC
            """, (state, days))
            rows = [dict(r) for r in cur.fetchall()]

        return _json_response({"state": state, "days": days, "runs": rows})
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# /api/health
# ---------------------------------------------------------------------------
@app.route("/api/health")
def health():
    try:
        conn = get_db()
        conn.close()
        db_ok = True
    except Exception:
        db_ok = False

    return jsonify({
        "status": "ok" if db_ok else "degraded",
        "db": "connected" if db_ok else "unreachable",
        "ts": datetime.now(timezone.utc).isoformat(),
    }), 200 if db_ok else 503


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=False)