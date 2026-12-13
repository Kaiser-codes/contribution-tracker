"""Start the app: python run.py

Listens on this computer only by default. Set CT_HOST=0.0.0.0 to also
serve the local network, so other devices on the same Wi-Fi/Ethernet
can open it (see README, "Share on your Wi-Fi / local network").
"""
import os

from tracker import create_app, lan_ipv4_addresses

app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("CT_PORT", "5000"))
    host = os.environ.get("CT_HOST", "127.0.0.1")
    print(f"\n  Contribution Tracker: http://localhost:{port}")
    if host in ("0.0.0.0", "::"):
        for ip in lan_ipv4_addresses():
            print(f"  On this network:    http://{ip}:{port}")
        print("  (Anyone on the same Wi-Fi/Ethernet can open those; login still required.)")
    elif host != "127.0.0.1":
        print(f"  On this network:    http://{host}:{port}")
    print(f"  Database: {app.config['DATABASE']}\n")
    app.run(host=host, port=port, debug=False)
