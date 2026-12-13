"""Start the app on this computer only: python run.py"""
import os

from tracker import create_app

app = create_app()

if __name__ == "__main__":
    port = int(os.environ.get("CT_PORT", "5000"))
    print(f"\n  Contribution Tracker: http://localhost:{port}\n  Database: {app.config['DATABASE']}\n")
    app.run(host="127.0.0.1", port=port, debug=False)
