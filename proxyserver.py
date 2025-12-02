#!/usr/bin/env python3
import os
from flask import Flask, request, render_template_string, send_from_directory
import requests

# ====== CONFIG ======
API_BASE = "http://localhost:8000"        # your microservice API
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(BASE_DIR, "cache")   # local folder to store photos
os.makedirs(CACHE_DIR, exist_ok=True)

app = Flask(__name__)


# ====== HELPERS ======

def cache_file_path(photo_id: str) -> str:
    """Absolute path on disk where we store this photo."""
    return os.path.join(CACHE_DIR, f"{photo_id}.jpg")


def cache_url(photo_id: str) -> str:
    """URL used in <img src="...">."""
    return f"/cache/{photo_id}.jpg"


def save_bytes_for_id(photo_id: str, content: bytes) -> None:
    """Save bytes to ./cache/<photo_id>.jpg."""
    with open(cache_file_path(photo_id), "wb") as f:
        f.write(content)


def ensure_cached(photo_id: str) -> bool:
    """
    Make sure ./cache/<photo_id>.jpg exists.
    If not cached, download from API /photo/{id}.
    Returns True if we have it, False otherwise.
    """
    path = cache_file_path(photo_id)
    if os.path.exists(path):
        return True

    try:
        r = requests.get(f"{API_BASE}/photo/{photo_id}", timeout=60)
        if r.ok:
            save_bytes_for_id(photo_id, r.content)
            return True
        else:
            return False
    except Exception:
        return False


def api_upload(file_storage, alt_key: str):
    """
    Call /upload on your API.
    - Reads file bytes once
    - Sends to API
    - On success, saves a local copy ./cache/<photo_id>.jpg
    Returns: (ok: bool, data: dict, photo_id or None)
    """
    content = file_storage.read()  # bytes
    files = {
        "file": (file_storage.filename, content, file_storage.mimetype or "application/octet-stream")
    }
    params = {"alt_key": alt_key}

    try:
        r = requests.post(f"{API_BASE}/upload", params=params, files=files, timeout=90)
    except Exception as e:
        return False, {"error": str(e)}, None

    try:
        data = r.json()
    except Exception:
        data = {"raw": r.text}

    if r.ok and "photo_id" in data:
        pid = str(data["photo_id"])
        save_bytes_for_id(pid, content)
        return True, data, pid

    return False, data, None


def api_find_similar(photo_id: str, k: int):
    """Call /find_similar/{photo_id}?k=... and return (ok, data)."""
    try:
        r = requests.get(f"{API_BASE}/find_similar/{photo_id}", params={"k": k}, timeout=90)
        try:
            data = r.json()
        except Exception:
            data = {"raw": r.text}
        return r.ok, data
    except Exception as e:
        return False, {"error": str(e)}


# ====== HTML TEMPLATE ======
HTML = """
<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>Photo Similarity Tester</title>
<style>
body { font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
       background:#f4f5f7; margin:0; padding:0; }
.container {
  max-width: 1100px; margin: 30px auto; background:#fff;
  padding: 30px; border-radius: 12px; box-shadow:0 10px 30px rgba(0,0,0,.08);
}
h1 { margin-top:0; margin-bottom:8px; }
h2 { margin-top:30px; }
.small { font-size:12px; color:#666; }
label { display:block; margin-top:10px; margin-bottom:4px; font-size:13px; font-weight:500; }
input[type="file"] { margin-top:6px; }
input[type="text"], input[type="number"] {
  padding:7px; width:260px; border-radius:6px; border:1px solid #bbb; font-size:14px;
}
.btn {
  margin-top:12px; padding:8px 18px; background:#2563eb; color:#fff;
  border-radius:18px; border:none; cursor:pointer; font-size:14px; font-weight:500;
}
.grid { display:flex; flex-wrap:wrap; gap:12px; margin-top:10px; }
.card {
  background:#fafafa; border:1px solid #ddd; border-radius:8px;
  padding:8px; font-size:12px; text-align:center;
}
img.pic {
  width:140px; height:140px; object-fit:cover;
  border-radius:6px; display:block; margin-bottom:4px;
}
pre {
  background:#111827; color:#f3f4f6;
  padding:10px; border-radius:8px; font-size:12px;
  max-height:200px; overflow-y:auto;
}
</style>
</head>
<body>
<div class="container">
  <h1>Photo Similarity Tester</h1>
  <div class="small">API: <code>{{ api_base }}</code></div>

  <!-- Batch Upload -->
  <h2>Batch Upload</h2>
  <form action="/batch_upload" method="post" enctype="multipart/form-data">
    <label>Select multiple photos</label>
    <input type="file" name="files" multiple required>
    <div class="small">(alt_key → a1, a2, a3, ... in sorted order)</div>
    <button class="btn" type="submit">Upload Batch</button>
  </form>

  {% if batch_results %}
    <h3>Uploaded (Batch)</h3>
    <div class="grid">
    {% for r in batch_results %}
      <div class="card">
        {% if r.url %}
          <img class="pic" src="{{ r.url }}">
        {% else %}
          <div style="width:140px;height:140px;background:#ddd;border-radius:6px;margin-bottom:4px;"></div>
        {% endif %}
        <div>ID: {{ r.photo_id }}</div>
        <div>alt_key: {{ r.alt_key }}</div>
      </div>
    {% endfor %}
    </div>
  {% endif %}

  <!-- Single Upload -->
  <h2>Single Upload</h2>
  <form action="/single_upload" method="post" enctype="multipart/form-data">
    <label>Photo</label>
    <input type="file" name="file" required>
    <label>alt_key</label>
    <input type="text" name="alt_key" placeholder="e.g. a10" required>
    <button class="btn" type="submit">Upload</button>
  </form>

  {% if single_result %}
    <h3>Uploaded (Single)</h3>
    <div class="card">
      {% if single_result.url %}
        <img class="pic" src="{{ single_result.url }}">
      {% else %}
        <div style="width:140px;height:140px;background:#ddd;border-radius:6px;margin-bottom:4px;"></div>
      {% endif %}
      <div>ID: {{ single_result.photo_id }}</div>
      <div>alt_key: {{ single_result.alt_key }}</div>
    </div>
  {% endif %}

  <!-- Find Similar -->
  <h2>Find Similar Photos</h2>
  <form action="/find_similar" method="post">
    <label>photo_id</label>
    <input type="text" name="photo_id" required>
    <label>k</label>
    <input type="number" name="k" value="5" min="1">
    <button class="btn" type="submit">Find</button>
  </form>

  {% if similar %}
    <h3>Query Photo (ID {{ similar.photo_id }})</h3>
    {% if query_url %}
      <div class="card">
        <img class="pic" src="{{ query_url }}">
        <div>ID: {{ similar.photo_id }}</div>
      </div>
    {% else %}
      <div class="small">Query photo not found in cache / download failed.</div>
    {% endif %}

    <h3>Similar Photos</h3>
    {% if similar_list %}
      <div class="grid">
      {% for p in similar_list %}
        <div class="card">
          {% if p.url %}
            <img class="pic" src="{{ p.url }}">
          {% else %}
            <div style="width:140px;height:140px;background:#ddd;border-radius:6px;margin-bottom:4px;"></div>
          {% endif %}
          <div>ID: {{ p.id }}</div>
          <div>dist: {{ "%.4f"|format(p.distance) }}</div>
        </div>
      {% endfor %}
      </div>
    {% else %}
      <div class="small">No similar photos returned.</div>
    {% endif %}

    <h4>Raw response</h4>
    <pre>{{ similar.raw }}</pre>
  {% endif %}

</div>
</body>
</html>
"""


# ====== ROUTES ======

@app.route("/")
def index():
    return render_template_string(HTML, api_base=API_BASE)


@app.route("/batch_upload", methods=["POST"])
def batch_upload():
    files = request.files.getlist("files")
    # sort by filename to have deterministic a1, a2, ...
    files_sorted = sorted(files, key=lambda f: f.filename)

    results = []
    for i, fs in enumerate(files_sorted, start=1):
        alt_key = f"a{i}"
        ok, data, pid = api_upload(fs, alt_key)
        if ok and pid:
            results.append({
                "photo_id": pid,
                "alt_key": alt_key,
                "url": cache_url(pid),
            })
        else:
            results.append({
                "photo_id": pid or "error",
                "alt_key": alt_key,
                "url": None,
            })

    return render_template_string(
        HTML,
        api_base=API_BASE,
        batch_results=results
    )


@app.route("/single_upload", methods=["POST"])
def single_upload():
    fs = request.files.get("file")
    alt_key = request.form.get("alt_key", "").strip()

    ok, data, pid = api_upload(fs, alt_key)
    result = None
    if ok and pid:
        result = {
            "photo_id": pid,
            "alt_key": alt_key,
            "url": cache_url(pid),
        }

    return render_template_string(
        HTML,
        api_base=API_BASE,
        single_result=result
    )


@app.route("/find_similar", methods=["POST"])
def find_similar_route():
    photo_id = request.form.get("photo_id", "").strip()
    k = int(request.form.get("k") or 5)

    ok, data = api_find_similar(photo_id, k)

    similar_obj = {"photo_id": photo_id, "raw": data}
    similar_list = []
    query_url = None

    if ok and isinstance(data, dict) and "similar" in data:
        # Make sure query photo is cached or download it
        if ensure_cached(photo_id):
            query_url = cache_url(photo_id)

        # data["similar"] is a list of {photo_id, distance}
        for item in data["similar"]:
            sid = str(item.get("photo_id"))
            dist = float(item.get("distance", 0.0))
            url = None
            if sid and ensure_cached(sid):
                url = cache_url(sid)

            similar_list.append({
                "id": sid,
                "distance": dist,
                "url": url,
            })

    return render_template_string(
        HTML,
        api_base=API_BASE,
        similar=similar_obj,
        similar_list=similar_list,
        query_url=query_url
    )


# Serve files from ./cache via /cache/<filename>
@app.route("/cache/<path:filename>")
def serve_cache(filename):
    return send_from_directory(CACHE_DIR, filename)


if __name__ == "__main__":
    # Run on http://localhost:5000
    app.run(debug=True, port=5000)
