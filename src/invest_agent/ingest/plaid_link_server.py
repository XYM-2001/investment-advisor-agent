"""Local Flask server for Plaid Link (optional `pip install .[plaid]`)."""

from __future__ import annotations

from invest_agent.ingest.plaid_provider import (
    _require_plaid,
    _to_dict,
    build_plaid_client,
)
from invest_agent.secrets import set_secret

LINK_HTML = """<!doctype html>
<html>
<head><title>Invest Agent - Link Account (Read-Only)</title></head>
<body style="font-family: sans-serif; max-width: 640px; margin: 40px auto; line-height: 1.5;">
  <h2>Link Brokerage Account (Read-Only Investments)</h2>
  <p>Access tokens are saved only to Windows Credential Manager (keyring).</p>
  <p><strong>Tip:</strong> Link Fidelity first with label <code>fidelity</code>, then change the label to <code>vanguard</code> and click <strong>Open Plaid Link</strong> again for Vanguard.</p>
  <label>Label (<code>fidelity</code> or <code>vanguard</code>): <input id="label" value="fidelity" /></label>
  <button id="link-btn">Open Plaid Link</button>
  <pre id="status" style="background: #f4f4f4; padding: 12px; margin-top: 16px; white-space: pre-wrap;"></pre>
  <script src="https://cdn.plaid.com/link/v2/stable/link-initialize.js"></script>
  <script>
    const statusEl = document.getElementById('status');
    document.getElementById('link-btn').onclick = async () => {
      statusEl.textContent = 'Creating Plaid Link token...';
      try {
        const res = await fetch('/create_link_token', {method: 'POST'});
        const data = await res.json();
        if (!res.ok) {
          statusEl.textContent = 'Error: ' + JSON.stringify(data, null, 2);
          return;
        }
        const handler = Plaid.create({
          token: data.link_token,
          onSuccess: async (public_token, metadata) => {
            const label = (document.getElementById('label').value || 'default').trim().toLowerCase();
            const ex = await fetch('/exchange_public_token', {
              method: 'POST',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify({public_token, label})
            });
            const exData = await ex.json();
            statusEl.textContent = (ex.ok ? 'Success: ' : 'Error: ') + JSON.stringify(exData, null, 2);
          },
          onExit: (err) => {
            if (err) statusEl.textContent = 'Plaid Link exited with error: ' + JSON.stringify(err, null, 2);
          }
        });
        handler.open();
      } catch (err) {
        statusEl.textContent = 'Request failed: ' + err;
      }
    };
  </script>
</body>
</html>
"""


def run_plaid_link_server(
    client_id: str, secret: str, env: str = "sandbox", port: int = 8765
) -> None:
    try:
        from flask import Flask, jsonify, request
    except ImportError as exc:
        raise RuntimeError(
            "Flask is required for Plaid Link UI. Install with: pip install .[plaid]"
        ) from exc

    _, _, plaid_models = _require_plaid()
    client = build_plaid_client(client_id, secret, env)
    app = Flask(__name__)

    @app.get("/")
    def index() -> str:
        return LINK_HTML

    @app.post("/create_link_token")
    def create_link_token():
        try:
            req = plaid_models.LinkTokenCreateRequest(
                products=[plaid_models.Products("investments")],
                client_name="Invest Agent (Read-Only)",
                country_codes=[plaid_models.CountryCode("US")],
                language="en",
                user=plaid_models.LinkTokenCreateRequestUser(client_user_id="local-user"),
            )
            resp = _to_dict(client.link_token_create(req))
            return jsonify({"link_token": resp["link_token"]})
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    @app.post("/exchange_public_token")
    def exchange_public_token():
        try:
            body = request.get_json(force=True)
            public_token = body["public_token"]
            label = str(body.get("label", "default")).strip().lower() or "default"
            req = plaid_models.ItemPublicTokenExchangeRequest(public_token=public_token)
            resp = _to_dict(client.item_public_token_exchange(req))
            set_secret(f"plaid_access_token:{label}", resp["access_token"])
            return jsonify({"status": "saved_to_keyring", "label": label})
        except Exception as exc:
            return jsonify({"error": str(exc)}), 400

    app.run(host="127.0.0.1", port=port)
