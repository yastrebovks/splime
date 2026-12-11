"""Owner session API; inherits loopback Host/Origin/CSRF/generation guards."""

from quart import jsonify, request
import asyncio


def register_telemetry_routes(app, service, *, envelope, body):
    t = service.telemetry

    @app.get("/personal/v1/telemetry")
    async def telemetry_status():
        return jsonify(envelope(await asyncio.to_thread(t.status)))

    @app.get("/personal/v1/telemetry/preview")
    async def telemetry_preview():
        return jsonify(envelope(await asyncio.to_thread(t.preview)))

    @app.get("/personal/v1/telemetry/export")
    async def telemetry_export():
        return jsonify(envelope(await asyncio.to_thread(t.export_local)))

    @app.post("/personal/v1/telemetry/privacy")
    async def telemetry_privacy():
        return jsonify(envelope(await asyncio.to_thread(t.privacy, await body({"enabled", "expected_revision"}))))

    @app.post("/personal/v1/telemetry/notice")
    async def telemetry_notice():
        await body(set())
        return jsonify(envelope(await asyncio.to_thread(t.notice)))

    @app.post("/personal/v1/telemetry/configure")
    async def telemetry_configure():
        return jsonify(envelope(await asyncio.to_thread(t.configure, await body({"collector_origin"}))))

    @app.post("/personal/v1/telemetry/send")
    async def telemetry_send():
        await body(set())
        with t.store.transaction() as c:
            s = t._read(c)
            s["next_attempt_at"] = 0
            t._write(c, s)
        t.kick(policy=True)
        return jsonify(envelope(t.status()))

    @app.post("/personal/v1/telemetry/reset")
    async def telemetry_reset():
        return jsonify(envelope(await asyncio.to_thread(t.reset, await body({"expected_revision"}))))

    @app.post("/personal/v1/telemetry/manage")
    async def telemetry_manage():
        from .telemetry_delivery import manage

        return jsonify(envelope(await asyncio.to_thread(manage, t, await body(None))))

    @app.post("/personal/v1/telemetry/account/start")
    async def account_start():
        from .telemetry_account import start

        value = await body(None)  # Optional fields are checked by the account contract.
        return jsonify(envelope(await asyncio.to_thread(start, t, value)))

    @app.post("/personal/v1/telemetry/account/complete")
    async def account_complete():
        from .telemetry_account import complete

        return jsonify(envelope(await asyncio.to_thread(complete, t, await body(None))))

    @app.get("/personal/v1/telemetry/local-runs")
    async def local_run_counts():
        from .telemetry_local_runs import local_runs

        return jsonify(envelope(await asyncio.to_thread(local_runs, t, request.args.get("period", "30d"))))
