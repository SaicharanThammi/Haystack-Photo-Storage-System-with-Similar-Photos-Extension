# SERVICES_EXPLANATION.md

## Table of contents

- services/api/main.py
- services/store/main.py
- services/similarity/main.py
- services/similarity/retrieval_system.py
- services/similarity/feature_extractor.py
- services/cache/main.py
- services/directory/main.py
- services/directory/models.py
- services/discovery/main.py

---

## conventions for this document

- Explanations are grouped by contiguous blocks so the description stays readable while still mapping closely to actual code lines.
- Each block explains purpose, parameters, edge cases, and failure modes.

---

## services/api/main.py

Purpose: API Gateway — upload, download, delete, find_similar, health. (Complete, grouped, line-level walkthrough.)

1. File docstring (top)

- Describes four main flows: upload, find_similar (branch), read, delete.

2. Imports

- os, json, httpx, random, logging, uvicorn, pika: standard & third-party libraries used across the gateway (HTTP clients, AMQP, logging, runtime).
- FastAPI components and typing: used for HTTP endpoints.

3. Logging setup

- LOG_DIR, ensure directory exists.
- API_LOG_FILE path.
- Configure root logger: set INFO, remove existing handlers to avoid duplicate logging, add file and console handlers with timestamped format. This ensures all logs produced by any module propagate to both console and file.

4. app = FastAPI(title="API Gateway")

- Creates the FastAPI application.

5. Environment configuration

- Read environment variables for discovery, directory, cache, similarity, rabbitmq; USE_RABBITMQ boolean flip. These control where the API sends requests.

6. STORE_PORTS parsing into \_STORE_MAP

- Parse store mapping string "store1=8101,...", split on commas, then on '=' to build \_STORE_MAP for resolving stores to URLs. Logs map for debugging.

7. make_store_url(store_id)

- Lookups \_STORE_MAP: if contains ':' treat as host:port return "http://host:port"; otherwise assume local port and return "http://localhost:port"; fallback to "http://localhost:8101" when unknown. Logs resolution decisions. Used to route read/append/delete requests to store instances.

8. \_get_directory_leader_url()

- Async function using httpx to call Discovery /leader with a 5s timeout.
- If 200 return leader URL. If 503 -> raise HTTPException(503). Other status -> 500. Connection error -> 503.
- Used for leader-only operations (allocate/commit/delete).

9. \_get_directory_read_url()

- Async function to call Discovery /replicas with timeout.
- On 200 choose a random url from returned "urls", return it. If empty/503 -> raise 503/500. Connection error -> 503.
- Used to load-balance reads across directory replicas.

10. publish_event(payload)

- If USE_RABBITMQ false: write JSON line to ./data/events.log (used when RabbitMQ disabled).
- If USE_RABBITMQ true: open pika.BlockingConnection, declare exchange 'photo.events' (topic, durable), publish with routing_key 'photo.uploaded' and persistent delivery_mode=2. Log errors. Best-effort (errors do not raise).

11. @app.post("/upload")

- Upload handler:
  - Read file bytes, compute size.
  - directory_leader_url = await \_get_directory_leader_url() (step: discovery)
  - Call allocate_write on Directory leader (10s timeout). On non-200 -> raise 500.
  - Parse allocation response (photo_id, logical_volume, cookie, replicas).
  - For each replica call store_url/volume/{lv}/append with headers X-Photo-ID, X-Cookie, X-Alt-Key and raw content (30s timeout). Track failed stores; if any -> raise HTTPException 500, abort upload (synchronous replication semantics).
  - On success of all stores call commit_write at Directory leader (5s). On failure -> 500.
  - publish_event({event:"photo.uploaded", photo_id, lv, replicas}) so workers can index; best-effort.
  - Return {"photo_id","logical_volume"}.

12. @app.get("/photo/{photo_id}") serve_photo

- Read handler:
  - directory_read_url = \_get_directory_read_url()
  - GET /photo/{photo_id} from directory_read_url to fetch metadata. If not found -> 404; if not active -> 410.
  - logical_volume, replicas from metadata.
  - Try cache GET CACHE_URL/cache/photo/{photo_id} with 5s timeout; if 200 return cached data (fast path).
  - On cache miss iterate replicas: GET {store_url}/volume/{lv}/read?photo_id=... with 10s, on first 200 -> best-effort POST to cache to warm it; then return bytes. If none succeed -> 503.
  - Robust error handling: logs and continues on individual store failures.

13. @app.delete("/photo/{photo_id}") delete_photo

- Delete handler:
  - directory_leader_url = \_get_directory_leader_url()
  - GET metadata from leader for existence; if not found -> 404.
  - POST /delete on Directory leader (marks metadata deleted). If fails -> 500.
  - For each replica call POST {store_url}/volume/{lv}/delete with JSON {"photo_id": photo_id}, collect failed replicas (non-200 or exceptions).
  - Try DELETE cache DELETE CACHE_URL/cache/photo/{photo_id} with 3s timeout; non-fatal.
  - Return {"status":"deleted", "failed_replicas": failed}.

14. @app.get("/find_similar/{photo_id}") find_similar

- Forwards request to SIMILARITY_URL/similar/{photo_id}?k=... with 60s timeout.
- 200 -> return json. 404 -> translate to 404. Others -> 502. request error -> 503.

15. /health and lifecycle hooks

- /health returns status object.
- startup/shutdown handlers log events.
- uvicorn run block when module executed directly.

Operational notes:

- Two-phase allocate/commit for safe metadata.
- Synchronous append to all replicas increases durability but reduces availability.
- Read path favors availability and low latency via cache.

---

## services/store/main.py

Purpose: Implements a Haystack-style store (append-only "haystack" files and a small index). The file below is explained block-by-block.

1. Imports

- os, json, hashlib, sys, typing Dict, fastapi primitives, uvicorn, logging.
- Used for filesystem operations, checksumming, HTTP API, logging.

2. Logging setup

- LOG_DIR from env, ensure directory exists, STREAM and File handlers set up similarly to API gateway. The log file is store.log; output includes "[STORE]" label. This aids per-service logs.

3. app = FastAPI(), STORE_ID, DATA_DIR, LV_CAPACITY_BYTES

- Read STORE_ID, DATA_DIR, LV_CAPACITY_BYTES from environment. LV_CAPACITY_BYTES default 1_000_000_000 if not set.
- Ensure DATA_DIR exists and log initial settings.

4. index, files dicts

- index: nested dict index[lv][photo_id] -> metadata {offset, size, alt_key, deleted, checksum}.
- files: open file-handle cache for each volume (append mode) to keep file handles open and reduce open/close overhead.

5. index_path_for / volume_path_for

- Construct expected paths: index JSON per logical volume and data file haystack\_{lv}.dat.

6. load_index(lv)

- If {lv}.idx.json exists read and parse JSON converting keys back to ints and populating index[lv].
- On errors logs exception and sets index[lv] = {} to keep running.

7. persist_index(lv)

- Writes index[lv] to disk as JSON with string keys. Called after any index change.

8. open_volume_file(lv)

- Ensures an open append-mode file handle exists in files dict; opens file in "ab+" and caches it. Logs file open.

9. get_volume_size(lv)

- Uses os.path.getsize to return current physical size; on missing file returns 0. On error logs and returns 0.

10. rebuild_index_from_volume(lv)

- Reads the haystack\_{lv}.dat file sequentially in frames:
  - Read 4 bytes header length (big-endian int), read header (JSON), parse photo_id, size, alt_key.
  - Read payload (size bytes) and then checksum (64 bytes hex string).
  - Reconstruct index entry for each needle with calculated offset and update offset pointer by 4 + header_len + size + checksum_len.
- If the file is absent index[lv] = {}, log and return.
- At success persist index to file and log counts.
- On any exception logs and sets index[lv] to {} and persists.

11. @app.on_event("startup") startup()

- On startup attempts to load index for default_lv = "lv-1"; if index empty but data size > 0 rebuild index from data file. Keeps initial volume in memory.

12. GET /volume/{lv}/stats

- Returns used_bytes via get_volume_size and configured LV_CAPACITY_BYTES. This endpoint used by Directory for capacity polling.

13. POST /volume/{lv}/append)

- Input headers: X-Photo-ID (int), X-Cookie (string), X-Alt-Key default "orig".
- Validations:
  - require x_photo_id header; missing -> 400.
  - Read request body bytes and size.
  - Check capacity: current_size + size > LV_CAPACITY_BYTES -> 413 Payload Too Large.
- Create header dict containing photo_id, alt_key, size, cookie, JSON encode to header_b.
- Compute checksum SHA256(data).hexdigest()
- Open fh = open_volume_file(lv), seek to end, get offset.
- Write header_len (4 bytes big-endian), header_b, data, checksum (sha256 hex) and flush. On failure -> 500.
- Update in-memory index[lv][photo_id] with offset,size,alt_key,deleted=False,checksum.
- persist_index(lv), log and return status dict with stored offset,size,checksum.

14. GET /volume/{lv}/read

- Validate photo_id present in query; if not -> 400.
- Cast photo_id, check if lv exists and photo_id in index; if not -> 404.
- If deleted -> 410.
- Use offset and size from index to open volume file and f.seek(offset).
- Read 4 bytes header len, header_raw (hlen bytes), read data (size), read 64-byte checksum.
- (header_raw is parsed only for sizing; header content not used on read path.)
- Optionally verify checksum matches index entry; mismatch -> 500.
- If OK return Response(content=data, media_type=application/octet-stream).
- On corrupt volume or unexpected errors -> HTTPException 500.

15. GET /volume/{lv}/exists

- Returns simple JSON describing whether photo_id exists in index, offset, size, deleted flag. Used for quick probes.

16. POST /volume/{lv}/delete)

- Body payload contains {"photo_id": ...}.
- If not found return {"status":"not_found"}.
- Mark entry deleted in index, persist index.
- Append delete marker JSON to data file as an atomic small frame (4 bytes length + marker JSON). This marker helps for auditing/compaction.
- Return {"status":"deleted","photo_id":photo_id}.

17. GET /health

- Returns totals: per-lv entry counts. Used for health check.

18. if **name** == "**main**"

- Start uvicorn on PORT env default 8101.

Operational notes:

- Append-only design for speed & simplicity.
- In-memory index + persisted JSON index file ensures quick reads—rebuild logic recovers from dat file.
- Capacity checks enforce local safety and help Directory decide rollovers.
- No explicit fsync after write - relies on OS flush; consider os.fsync for stronger durability.

---

## services/similarity/retrieval_system.py

Purpose: Retriever and FAISS wrapper for master node — indexing, saving/loading, searching. Walkthrough:

1. Imports

- os, json, faiss, numpy, datetime, logging, typing. Also ImageFeatureExtractor from feature_extractor (assumed present in same folder).
- Setup basic logging.

2. class ImageRetrievalSystem.**init**

- Initializes ImageFeatureExtractor to know feature_dim.
- Accepts index_path & metadata_path optional; if files present, load; otherwise create faiss.IndexFlatL2(feature_dim).
- Use GPU when use_gpu True with \_to_gpu() helper.
- Sets is_trained True since Flat index not trained.

3. \_to_gpu()

- If GPU requested, try to move index to GPU with StandardGpuResources and faiss.index_cpu_to_gpu; on failure logs and continues with CPU.

4. index_images(image_dir)

- Iterate over files in image_dir matching image extensions.
- For each path:
  - extract_features(path) -> feat (numpy)
  - self.index.add(np.array([feat])) -> adds feature
  - new_id = self.index.ntotal - 1 ; add metadata mapping new_id -> {photo_id, path, timestamp}
- Log count. On errors skip files.

5. add_single_image(image_path, photo_id)

- Single-image add path: extract_features, self.index.add, update metadata mapping by new_id, save index & metadata to disk if both paths configured. Returns new_id.

6. search(query_path, k=5)

- Query by image file path: extract features, clamp k to index.ntotal, index.search returns distances and indices (L2 distances).
- For each found index if in metadata produce result dict with photo_id, distance, path.
- Return sorted results by distance.

7. find_path_by_id(photo_id)

- Linear scan metadata to map photo_id to stored path; returns None if not found.

8. save / load

- save writes index (GPU -> CPU if needed) to index_path and writes metadata map to metadata_path.
- load reads index via faiss.read_index and metadata JSON, and moves index to GPU if use_gpu.

Operational notes:

- Works with in-process feature extractor, not networked — in this repo the master accepts vectors via RabbitMQ or worker threads.
- Metadata indexing uses numeric FAISS ids associated to photo id strings.

---

## services/similarity/feature_extractor.py

Purpose: Image feature extraction using torchvision ViT_B_16 to produce normalized float32 vectors for FAISS.

1. Imports

- torch, torchvision models, transforms, PIL.Image, numpy, typing Optional, logging.

2. class ImageFeatureExtractor.**init**

- Determine device: 'cuda' if available else 'cpu' unless overridden.
- Load ViT-B/16 model weights (IMAGENET1K_V1).
- Replace model.forward with \_forward_features to return CLS token embedding (the script stores original_forward but uses replacement).
- Set model to eval mode and move to device.
- Set feature_dim = 768 (ViT-B/16 representation dimension).
- Build transforms pipeline: Resize(224), CenterCrop(224), ToTensor, Normalize(ImageNet mean/std).
- Log chosen device.

3. \_forward_features(self,x)

- Custom forward that:
  - calls model.\_process_input(x) to convert inputs to patch embeddings,
  - replicates/class token shape appropriately,
  - concatenates token to patch sequence,
  - passes through encoder and returns x[:,0] (CLS token embedding).
- This mirrors typical ViT usage for embeddings.

4. extract_features(image_path)

- Loads image via PIL, convert RGB, apply transforms, unsqueeze batch dimension and move to device.
- features = self.model(image)
- Move features to CPU and numpy; squeeze to 1D vector.
- Compute L2 norm; if > 0 normalize features to unit length.
- Cast to np.float32 to ensure FAISS compatibility (important).
- Exceptions are logged and re-raised.

Notes:

- Model is heavy (resource needs): GPU recommended for throughput.

---

## services/similarity/main.py

Purpose: Combined MASTER / WORKER service. At runtime mode chosen by SERVICE_MODE env var.

Block-by-block:

1. Imports and global configuration

- os, json, asyncio, threading, logging, pika, httpx, uvicorn, numpy, FastAPI etc.
- MODE = SERVICE_MODE default MASTER.
- RABBITMQ_URL, API_URL, DATA_DIR configuration.

2. get_channel()

- Create pika.BlockingConnection and channel using RABBITMQ_URL; returns both.

3. If MODE == "WORKER"

- Import ImageFeatureExtractor; instantiate extractor and ensure DATA_DIR exists.
- download_image(photo_id): builds local path DATA_DIR/photo_id.jpg; if exists return path; otherwise GET http://API_URL/photo/{photo_id} with httpx client (timeout 30s) and store to local_path.
- worker_callback(ch, method, properties, body):
  - JSON decode event; if event == photo.uploaded extract photo_id, download image, extract features vector via extractor.extract_features(path).
  - Construct message payload {event:"vector.ready", photo_id, path, vector:list}, publish to 'vector_queue' (durable), ack message.
  - On exception log and nack without requeue.
- start_worker(): connect to rabbit, declare 'photo.events' exchange topic durable, declare similarity_worker_queue bound to photo.uploaded, also declare 'vector_queue' durable, consume queue with worker_callback.

4. If MODE == "MASTER"

- Import ImageRetrievalSystem; instantiate similarity_system with index & metadata file paths, use_gpu False.
- FastAPI app for master APIs.
- master_callback(ch, method, properties, body):
  - JSON decode event; if event == vector.ready: photo_id, vector -> convert vector -> add to similarity_system.index.add, add metadata mapping new ID to photo_id and path, save index to disk, ack.
  - On exception log and nack no requeue.
- start_master_consumer():
  - Connect to rabbit, ensure vector_queue declared, consume vector_queue with master_callback.
- Start consumer thread (daemon) at module start.
- Expose GET /similar/{photo_id}?k=5 endpoint:
  - find path by photoId from similarity_system.index metadata; if not found -> 404.
  - Lazily instantiate an extractor on app if not present (ImageFeatureExtractor) to compute vector for the stored path; compute query_feat and call similarity_system.index.search(query_feat,k).
  - For each result if not the same photo_id produce result with photo_id and distance.
  - return json.

5. If executed directly start uviicorn host 0.0.0.0 port 8000.

Operational notes:

- Worker uses RabbitMQ events emitted by API to compute vector and publish vectors to master.
- Master accepts vectors on vector_queue, adds them to FAISS, saves index.
- Master also does on-the-fly similarity by re-extracting the stored image features; this duplicates some computation but is a simple approach.

---

## services/cache/main.py

Purpose: Simple on-disk LRU & TTL cache service storing raw bytes by photo_id.

1. Module docstring / imports

- fastapi, logging, os, time, json, asyncio, OrderedDict, Response, Request, etc.

2. Logging & setup

- LOG_DIR, CACHE_LOG_FILE ensure exists.
- Add FileHandler to root_logger only if not already attached for this file to avoid double-handlers in reuse.
- DATA_DIR path for cache files.

3. Cache parameters

- MAX_CACHE_SIZE_BYTES default 10 MB, MAX_ITEMS default 20, TTL_SEC default 60s, SWEEP_INTERVAL default 10s.
- Initialize cache_index OrderedDict and total_cache_bytes global.

4. Helpers

- now(): wrapper to return time.time()
- file_path(photo_id): path location Data dir photo_id.bin
- is_expired(meta) returns meta["expiry"] < now()
- touch(photo_id): refresh TTL and move item to MRU by pop/insert, update last_access and expiry
- remove_from_cache(photo_id): pop metadata, decrement total_cache_bytes, remove file on disk if exists
- evict_if_needed(): evict expired keys first, then while total_cache_bytes or items exceed quotas pop LRU items and remove them, return list evicted
- sweep_loop(): coroutine that periodically runs evict_if_needed every SWEEP_INTERVAL seconds and logs sweeps

5. FastAPI app lifecycle

- startup: create task app.state.sweeper = create_task(sweep_loop())
- shutdown: cancel sweeper task and handle cancellation

6. Endpoints

- GET /cache/exists/{photo_id}: return exists true/false and size; on expiry remove entry.
- GET /cache/photo/{photo_id}: if exists and not expired then touch and read file bytes return Response, if file missing remove and return 404.
- POST /cache/photo/{photo_id}: read request body, write to tmp file then atomically replace target, update cache_index metadata with size last_access expiry, evict_if_needed, return stored metadata.
- DELETE /cache/photo/{photo_id}: if not in index try to remove file if present and return not_found, else remove and return deleted.
- GET /cache/stats: return items, bytes stored and configured limits.
- GET /health: simple health returning items count.

7. uvicorn run when executed directly.

Operational notes:

- Cache is best-effort and not a source of truth.
- Eviction policy TTL + LRU by OrderedDict.
- Uses on-disk storage for persisted file content (helps memory use).

---

## services/directory/models.py

Purpose: sqlite model helpers implementing directory metadata (volumes, photos, replication_state).

1. Imports, logging, DB path & default capacity

- sqlite3, contextlib.closing, os, json, logging, typing List/Dict, re.
- DB path from ENV default data/directory.db.
- DEFAULT_LV_CAPACITY_BYTES default from env.

2. init_db()

- Ensure DB dir exists, connect to sqlite DB, create tables if not exist:
  - volumes: logical_volume primary key, replicas (CSV string), capacity_bytes, used_bytes, is_writable, status, created_at.
  - photos: photo_id autoincrement, logical_volume, alt_key default 'orig', cookie, replicas string, status default 'alloc', created_at.
  - replication_state: per-replica state queued with photo_id, replica_node, status, attempts, last_error, updated_at.
- Add backward compatibility: check if "alt_key" exists in photos, if not add column. Commit at end.

3. get_next_lv_id()

- Query volumes ordered desc, match lv-N via regex and compute next LV id (e.g. last lv-1 -> return lv-2), otherwise return lv-1.

4. update_volume_usage(logical_volume, size_to_add)

- Fetch used_bytes and capacity_bytes; compute new_used.
- If new_used > capacity \*0.95 mark is_writable=0 and update used_bytes return False (indicating rollover needed).
- Else update used_bytes commit and return True.

5. insert_new_volume(logical_volume, replicas)

- Insert new volume row with replicas CSV and capacity default; commit.

6. volume_exists(logical_volume)

- return True/False if present.

7. choose_volume_for_write(size, available_stores)

- Query for a writable LV (LIMIT 1). If exists compute used and capacity; if used+size > capacity\*0.95 trigger rollover: mark is_writable=0 and set row=None to create new one.
- If no row (no writable volume): create a new lv via get_next_lv_id and insert_new_volume with available_stores. Return selected logical_volume and replicas list.
- If no available_stores provided raise RuntimeError.

8. allocate_write(size, alt_key, available_stores)

- Generate cookie uuid4 hex slice 16 chars.
- Call choose_volume_for_write; get logical_volume and replicas.
- Insert a photos row with status 'alloc' and commit to produce photo_id (AUTOINCREMENT).
- Return dict with photo_id, logical_volume, cookie, replicas.

9. commit_write(photo_id)

- Validate photo exists and set status 'active'. Return commit response.

10. get_photo(photo_id)

- Select photo row by id; if not found return None; parse replicas string into list and return dict of metadata.

11. mark_deleted(photo_id)

- Validate exists and update status to 'deleted'.

12. get_all_photos_data() -> list of records:

- Return all photos rows with parsed replicas list. Used for replication snapshot.

13. sync_photos_from_dump(photo_dump)

- Insert or replace photos records from snapshot to DB. Use executemany to insert/replace many rows. Commit.

14. list_all_photos()

- Return total and list of {photo_id, logical_volume, alt_key, status}.

Operational notes:

- Centralized metadata authoritative source.
- Two-phase allocation and commit ensures physical writes occur before metadata is active.
- Volume rollover logic handles storage limits in Directory.

---

## services/directory/main.py

Purpose: FastAPI Directory service (primary/replica) with RabbitMQ publisher for metadata replication.

1. File docstring & imports

- Setup logging similar to other services.

2. Database initialization

- models.init_db() called at import time inside try/except - ensures DB and tables are ready.

3. Configuration

- DIRECTORY_MODE from env default "primary". DISCOVERY_SERVICE_URL, SERVICE_NAME, AVAILABLE_STORES list, RABBITMQ_URL, REGISTRATION_INTERVAL, INITIAL_VOLUME_ID default "lv-1".
- Logs service metadata.

4. RabbitMQ publisher helpers: setup_rabbitmq_publisher, close_rabbitmq_publisher

- Manage BlockingConnection and Channel. Declare exchange 'directory.updates' topic durable for published metadata updates.

5. publish_directory_update(operation, payload)

- Only runs on primary: prepare routing key "dir.{operation}", body includes timestamp and source, publish with delivery_mode=2. If channel missing, attempt reconnect. On failure log and continue.

6. Pydantic request/response models

- AllocateReq(size:int, alt_key optional)
- AllocateResp(photo_id, logical_volume, cookie, replicas list)
- CommitReq(photo_id)
- DeleteReq(photo_id)

7. check_and_initialize_volume()

- On startup ensure INITIAL_VOLUME_ID exists, if not create initial volume using AVAILABLE_STORES list by models.insert_new_volume. If not provided AVAILABLE_STORES raise RuntimeError.

8. register_and_check_promotion()

- Periodic loop runs:
  - Build internal_url f"http://{SERVICE_NAME}:8001" and POST to Discovery /register/{SERVICE_NAME} with {url, mode, health}.
  - GET /leader; if leader's service_name equals SERVICE_NAME and directory_mode != primary -> set primary and setup rabbit publisher (promotion).
  - If leader != service name but local mode is primary then demote to replica and close rabbit publisher.
  - Sleep REGISTRATION_INTERVAL (handles cancellation)
  - On errors log.

9. startup_event()

- check_and_initialize_volume() ensures starting volumes exist.
- If DIRECTORY_MODE == 'primary' setup_rabbitmq_publisher().
- Start app.state.discovery_task asyncio.create_task(register_and_check_promotion()).

10. shutdown_event()

- close_rabbitmq_publisher(); cancel discovery_task and wait for cancellation.

11. ensure_primary()

- If DIRECTORY_MODE != 'primary' raise HTTPException(405) to prevent writing on replica.

12. POST /allocate_write

- ensure_primary(); call models.allocate_write(size, alt_key, available_stores=AVAILABLE_STORES); attempt to update models.update_volume_usage(logical_volume,size) (best-effort) and publish_directory_update("ALLOCATE", payload) so replicas can catch up.

13. POST /commit_write

- ensure_primary(); call models.commit_write(photo_id) and publish_directory_update("COMMIT", payload) to notify replicas.

14. POST /delete

- ensure_primary(); call models.mark_deleted(photo_id) and publish_directory_update("DELETE", payload) for replication; return result.

15. GET /photo/{photo_id}

- Return metadata using models.get_photo(photo_id) for both primary and replicas.

16. GET /photos

- list_all_photos() returns summary list, used for admin or snapshot.

17. Health/status endpoints and snapshot sync:

- GET /health returns DB path & mode.
- GET /status returns total photos and timestamp.
- GET /sync/full-dump returns entire dataset for snapshot bootstrap: only primary allowed.

18. If **main** uvicorn run port default 8001

Operational notes:

- Uses Discovery service to register and detect promotion/demotion.
- Primary publishes updates to RabbitMQ 'directory.updates' exchange for replicas to consume (not shown in code but implied).
- Volume initialization & rollover safe-guards exist.

---

## services/discovery/main.py

Purpose: Service registry and leader election.

1. Imports & logging

- Basic setup similar to others. DISCOVERY_LOG_FILE path.

2. DATA_FILE, TTL_SEC, pydantic models

- Config for persistent registry file and TTL for registrations (default 15s).
- ServiceRegistration: model for register payload (url, mode, health).
- ServiceStatus: internal model (url, mode, last_seen, health, service_name).

3. registry: Dict[str, ServiceStatus]

- In-memory registry loaded from DATA_FILE on startup.

4. load_registry() / persist_registry()

- load_registry: read persistent JSON and convert to ServiceStatus objects; if missing add service_name based on key.
- persist_registry: write registry entries back to disk using model_dump.

5. prune_and_get_healthy()

- Remove entries whose last_seen older than TTL_SEC; log pruned services; return healthy ones with health == 'ok'.

6. elect_new_leader(healthy_instances)

- Deterministically elect the "lowest" service_name lexicographically as primary; update that registry entry mode='primary', log election and persist.

7. determine_current_leader()

- Runs prune_and_get_healthy(); find current primary among healthy instances; if not found run elect_new_leader.

8. startup / shutdown lifecycle

- On startup load_registry. On shutdown persist_registry.

9. POST /register/{service_name}

- Accepts ServiceRegistration payload and upserts registry[service_name] with last_seen time and preserves current primary if already set to primary. Calls determine_current_leader after update. Returns {"status":"registered"}.

10. GET /leader

- Uses determine_current_leader to pick and returns {"url":leader.url, "service_name":..., "mode":...} or HTTP 503 if none.

11. GET /replicas

- Uses prune_and_get_healthy to return urls list for read load balancing (if none -> 503).

12. GET /health

- Returns registry length and status ok.

13. uvicorn run if **main**

Operational notes:

- Leader election deterministic based on service_name avoids split-brain if Discovery is authoritative.
- TTL determines failover sensitivity.
- Discovery used by API & Directory for leader selection and read location.

## Architectural decisions — reasoning

This section explains "why" key architecture choices were made and the trade-offs considered. Use these points during your demo to justify design decisions and to discuss alternatives.

- Two‑phase write (allocate → append → commit)

  - Why: Prevents metadata from becoming visible until all physical writes succeed. This avoids dangling references where Directory marks a photo active but stores don't actually contain the data.
  - Benefit: Stronger correctness for reads after successful uploads.
  - Trade-offs: Increased latency; requires extra RPC round-trips. Alternative: quorum-based writes or embedded consensus (Raft) in Directory to reduce failure windows.

- Synchronous replication to all replicas on upload

  - Why: Guarantees that once upload returns success, every replica contains the same bytes (stronger durability).
  - Benefit: Simplifies read-side guarantees (no phantom misses on recently uploaded items).
  - Trade-offs: If any replica is slow or down, the write fails — lowers write availability. Alternative: N-of-M quorum writes (e.g., majority) or async replication with reconciliation to favor availability.

- Directory primary + read replicas + Discovery TTL leader election

  - Why: Central single-writer semantics keep metadata consistent while read replicas scale reads.
  - Leader election via Discovery with heartbeat/TTL is simple and deterministic for the demo environment.
  - Trade-offs: Discovery is a single source of truth — it must be highly available. For production: consider consensus protocols (Raft) for Directory to avoid dependence on a separate registry and to provide stronger guarantees.

- Append-only store files (Haystack-style)

  - Why: Maximizes write throughput and simplifies append and snapshot semantics. Index files allow fast reads.
  - Benefit: Fast contiguous writes; simple crash recovery by rebuilding index from data files.
  - Trade-offs: Requires periodic compaction to reclaim space; not suited for in-place updates. This matches Haystack design goals (high throughput for cold object storage).

- Cache is best‑effort, LRU + TTL eviction

  - Why: Cache accelerates common reads and protects stores under high read load.
  - Benefit: Warm cache drastically reduces latency and network I/O.
  - Trade-offs: Cache incoherency on deletes/updates — design accepts eventual consistency; cache purge is best-effort.

- Asynchronous similarity indexing (RabbitMQ / fallback)

  - Why: Vector embedding extraction and FAISS indexing are CPU/GPU intensive. Keeping indexing off the write path keeps uploads fast and resilient.
  - Benefit: Upload latency stays low; indexing is durable via message queue.
  - Trade-offs: Eventual consistency — newly uploaded photos may not appear immediately in similarity results.
  - Fallback file log supports local development without RabbitMQ but lacks delivery guarantees.

- FAISS index and model choices

  - Why: FAISS is widely used for high-speed vector search. ViT embeddings offer strong visual similarity.
  - Choices: Flat indexes give exact results but scale poorly; IVF/HNSW approximate indexes trade accuracy for latency and memory efficiency.
  - Trade-offs: GPU gives faster embeddings and large-index search, but increases infrastructure complexity. Normalizing vectors enables cosine similarity.

- Timeouts, retries, and observability

  - Why: Explicit timeouts on RPCs prevent blocking and improve fail-fast behavior.
  - Benefit: System remains responsive under partial failures.
  - Trade-offs: Need to tune timeouts; consider adding exponential backoff and idempotency protections.
  - Improvements: Add metrics (Prometheus), distributed tracing (OpenTelemetry), and structured logs for production readiness.

- Simplicity for demo vs production hardening
  - Why: Architectural choices favor clarity and a strong demoable correctness model (two-phase writes, simple Discovery, clear event flows).
  - Production hardening options:
    - Implement consensus (Raft) for Directory.
    - Use quorum writes replacing "all-replicas" blocking semantics.
    - Add fsync and durable fs semantics on stores for higher durability.
    - Add stronger retry policies and backpressure handling.
    - Scale similarity with sharded FAISS indexes and batching.

Summary

- The design prioritizes correctness and clarity for key operations (upload commit semantics and eventual consistency for indexing), while using best-effort components (cache, event publishing fallback) to keep the system demonstrable and resilient in a development/test environment. For production, each of the above choices should be revisited with workload, SLOs, and operational constraints in mind.
