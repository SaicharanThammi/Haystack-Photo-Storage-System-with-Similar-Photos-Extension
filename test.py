#!/usr/bin/env python3
import os
import argparse
import requests

BASE_URL = "http://localhost:8000"   # change if needed


def upload_photo(file_path: str, alt_key: str, base_url: str = BASE_URL):
    """Upload a single photo."""
    url = f"{base_url}/upload"
    params = {"alt_key": alt_key}

    with open(file_path, "rb") as f:
        files = {"file": (os.path.basename(file_path), f)}
        resp = requests.post(url, params=params, files=files)

    resp.raise_for_status()
    return resp.json()   # expect JSON containing photo_id etc.


def upload_batch(folder: str, base_url: str = BASE_URL):
    """Upload all files in a folder as a1, a2, ..."""
    # filter only common image extensions
    exts = {".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp"}
    files = [
        os.path.join(folder, f)
        for f in sorted(os.listdir(folder))
        if os.path.splitext(f.lower())[1] in exts
    ]

    if not files:
        print("No image files found in:", folder)
        return

    uploaded_ids = []
    for i, path in enumerate(files, start=1):
        alt_key = f"a{i}"
        print(f"Uploading {path} with alt_key={alt_key} ...")
        try:
            data = upload_photo(path, alt_key, base_url)
            # adjust key name if your API uses something else
            photo_id = data.get("photo_id") or data.get("id")
            uploaded_ids.append(photo_id)
            print("  -> uploaded, photo_id:", photo_id)
        except requests.HTTPError as e:
            print("  !! upload failed:", e.response.status_code, e.response.text)

    print("\nUploaded photo_ids:", uploaded_ids)


def find_similar(photo_id: str, k: int = 5, base_url: str = BASE_URL):
    """Call /find_similar/{photo_id}?k=... and print similar IDs."""
    url = f"{base_url}/find_similar/{photo_id}"
    params = {"k": k}
    resp = requests.get(url, params=params)
    resp.raise_for_status()
    data = resp.json()

    # adjust this depending on your actual response format
    similar_ids = data.get("similar_ids") or data
    print("Similar photo_ids for", photo_id, ":", similar_ids)
    return similar_ids


def main():
    parser = argparse.ArgumentParser(description="Client for photo API")
    sub = parser.add_subparsers(dest="cmd", required=True)

    # upload-batch
    p_up = sub.add_parser("upload-batch", help="Upload all images in a folder")
    p_up.add_argument("folder", help="Folder containing images")
    p_up.add_argument("--base-url", default=BASE_URL)

    # find-similar
    p_fs = sub.add_parser("find-similar", help="Find similar photos")
    p_fs.add_argument("photo_id", help="Existing photo_id")
    p_fs.add_argument("-k", type=int, default=5, help="Number of similar photos")
    p_fs.add_argument("--base-url", default=BASE_URL)

    args = parser.parse_args()

    if args.cmd == "upload-batch":
        upload_batch(args.folder, args.base_url)
    elif args.cmd == "find-similar":
        find_similar(args.photo_id, args.k, args.base_url)


if __name__ == "__main__":
    main()
