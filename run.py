"""Development server. Containers run the service under gunicorn instead (see Dockerfile)."""

from wsgi import app

if __name__ == "__main__":
    # Port 7101 matches Retailer:Api:RetailerServiceBaseUrl in the app's src/App/appsettings.json.
    app.run(host="127.0.0.1", port=7101, debug=True)
