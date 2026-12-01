import argparse
import hashlib
import os

import ijson
import redis


REDIS_URL = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
CURRENT_KEY = "airbnb-recommendation:distances:v2:current"
IMPORT_BATCH_SIZE = 10
QUERY_BATCH_SIZE = 200


def import_distances(file_path):
    client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    digest = hashlib.sha256()
    with open(file_path, "rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    prefix = f"airbnb-recommendation:distances:v2:{digest.hexdigest()}"
    index_key = f"{prefix}:origins"
    marker_key = f"{prefix}:complete"

    count = client.get(marker_key)
    if count is None:
        print("Importing all precomputed distances into Redis...")
        pipe = client.pipeline(transaction=False)
        count = 0
        with open(file_path, "rb") as source:
            for origin, distances in ijson.kvitems(source, ""):
                values = {destination: str(distance) for destination, distance in distances.items()}
                values["_present"] = "1"
                pipe.hset(f"{prefix}:{origin}", mapping=values)
                pipe.sadd(index_key, origin)
                count += 1
                if count % IMPORT_BATCH_SIZE == 0:
                    pipe.execute()
        pipe.execute()
        if client.scard(index_key) != count:
            raise RuntimeError("Redis import has an unexpected number of origin nodes.")
        client.set(marker_key, count)
        print(f"Imported distances for {count} origin nodes.")

    if client.scard(index_key) != int(count):
        raise RuntimeError("Redis distance cache is incomplete; clear its keys and reimport it.")
    client.set(CURRENT_KEY, prefix)


def load_distances(museum_nodes, origin_nodes):
    client = redis.Redis.from_url(REDIS_URL, decode_responses=True)
    museum_ids = sorted({str(node) for node in museum_nodes})
    origins = list(dict.fromkeys(str(node) for node in origin_nodes))
    prefix = client.get(CURRENT_KEY)
    if prefix is None:
        raise RuntimeError("Redis distances are not imported. Run python redis_distance_cache.py first.")
    index_key = f"{prefix}:origins"
    count = client.get(f"{prefix}:complete")
    if count is None or client.scard(index_key) != int(count):
        raise RuntimeError("Redis distance cache is incomplete; clear its keys and reimport it.")

    result = {}
    for start in range(0, len(origins), QUERY_BATCH_SIZE):
        batch = origins[start:start + QUERY_BATCH_SIZE]
        pipe = client.pipeline(transaction=False)
        for origin in batch:
            pipe.sismember(index_key, origin)
            pipe.hmget(f"{prefix}:{origin}", ["_present", *museum_ids])
        responses = pipe.execute()
        for origin, exists, values in zip(batch, responses[::2], responses[1::2]):
            if exists and values[0] is None:
                raise RuntimeError(f"Redis distance cache is missing origin {origin}; clear its keys and reimport it.")
            if exists:
                result[origin] = {
                    destination: float(value)
                    for destination, value in zip(museum_ids, values[1:])
                    if value is not None
                }
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Import precomputed distances into Redis.")
    parser.add_argument("file", nargs="?", default="data/shortest_distances.json")
    args = parser.parse_args()
    import_distances(args.file)
