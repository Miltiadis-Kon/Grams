#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/process_playlist.py — Resumable Recipe Ingestion Engine for Grams
========================================================================
Processes recipe videos sequentially.
If any API error occurs (e.g. Groq 401 Unauthorized, 403 Forbidden, 429 Quota/Rate Limit),
it immediately stops execution, saves the exact recipe where it stopped to a persistent
checkpoint file (data/ingest_checkpoint.json), and allows resuming seamlessly the next day.
"""

import os
import sys
import json
import time
import logging
from datetime import datetime
from typing import List, Dict, Any, Optional

# Ensure UTF-8 output on Windows terminal
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8', errors='backslashreplace')
if sys.stderr.encoding and sys.stderr.encoding.lower() != 'utf-8':
    sys.stderr.reconfigure(encoding='utf-8', errors='backslashreplace')

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import config
from helpers.engine import RecipeEngine
from recipe_processor.inference_router import ApiKeyError

CHECKPOINT_PATH = os.path.join(BASE_DIR, "data", "ingest_checkpoint.json")

# Built-in fallback list of known recipe videos from playlist
KNOWN_RECIPE_VIDEOS = [
    {"id": "7660019682480508191", "url": "https://www.tiktok.com/@noahperlofit/video/7660019682480508191"},
    {"id": "7664529268256427284", "url": "https://www.tiktok.com/@benmoore_coach/video/7664529268256427284"},
    {"id": "7672763431329565983", "url": "https://www.tiktok.com/@giovannisiracusaa/video/7672763431329565983"},
    {"id": "7641582274529594632", "url": "https://www.tiktok.com/@tabemono.bygrace/video/7641582274529594632"},
    {"id": "7659367329381322006", "url": "https://www.tiktok.com/@dinnerbyben/video/7659367329381322006"},
    {"id": "7660218141707980054", "url": "https://www.tiktok.com/@g.cooks_/video/7660218141707980054"},
    {"id": "7661273482776284436", "url": "https://www.tiktok.com/@thepurplecupcake_/video/7661273482776284436"},
    {"id": "7659485638449794326", "url": "https://www.tiktok.com/@livekitchen/video/7659485638449794326"},
    {"id": "7659022462377577750", "url": "https://www.tiktok.com/@argiskitchen/video/7659022462377577750"},
    {"id": "7659071858679106838", "url": "https://www.tiktok.com/@the_hungry_kat/video/7659071858679106838"},
    {"id": "7251946119909952795", "url": "https://www.tiktok.com/@petros_maounatzis/video/7251946119909952795"},
]

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)-7s | %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout)
    ]
)
logger = logging.getLogger("process_playlist")


def load_checkpoint() -> Dict[str, Any]:
    """Load existing checkpoint if present."""
    if os.path.exists(CHECKPOINT_PATH):
        try:
            with open(CHECKPOINT_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.warning("Could not read checkpoint file: %s. Starting fresh.", e)
    return {
        "completed_ids": [],
        "stopped_at": None,
        "stats": {"added": 0, "not_added": 0, "skipped": 0, "errors": 0},
        "last_updated": None
    }


def save_checkpoint(
    completed_ids: List[str],
    stopped_at: Optional[Dict[str, Any]],
    stats: Dict[str, int]
) -> None:
    """Save checkpoint atomically to disk."""
    os.makedirs(os.path.dirname(CHECKPOINT_PATH), exist_ok=True)
    data = {
        "completed_ids": completed_ids,
        "stopped_at": stopped_at,
        "stats": stats,
        "last_updated": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    }
    tmp_path = CHECKPOINT_PATH + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp_path, CHECKPOINT_PATH)
    logger.info("Saved progress checkpoint to: %s", CHECKPOINT_PATH)


def resolve_playlist_url(raw_url: str) -> str:
    """Resolve redirects for playlist URLs."""
    if "tiktok.com" in raw_url:
        try:
            import requests
            headers = {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                )
            }
            r = requests.get(raw_url, headers=headers, allow_redirects=True, timeout=10)
            return r.url
        except Exception as e:
            logger.warning("Failed to resolve URL redirect: %s", e)
    return raw_url


def main():
    logger.info("================================================================================")
    logger.info("  GRAMS — RESUMABLE RECIPE INGESTION ENGINE")
    logger.info("================================================================================")

    # 1. Determine playlist URL or target videos
    target_url = sys.argv[1] if len(sys.argv) > 1 and not sys.argv[1].startswith("--") else os.environ.get("TIKTOK_PLAYLIST_URL", "https://vm.tiktok.com/ZN9jNUVd4qWnw-0AhXA/")
    force = "--force" in sys.argv or "--reprocess" in sys.argv

    checkpoint = load_checkpoint()
    completed_ids = set(checkpoint.get("completed_ids", []))
    stats = checkpoint.get("stats", {"added": 0, "not_added": 0, "skipped": 0, "errors": 0})

    if checkpoint.get("stopped_at"):
        logger.info("RESUMING: Found previous stopped checkpoint:")
        logger.info("  Stopped recipe: %s", checkpoint["stopped_at"].get("recipe_id"))
        logger.info("  Reason: %s", checkpoint["stopped_at"].get("reason"))
        logger.info("  Previously completed: %d recipes", len(completed_ids))

    try:
        engine = RecipeEngine()
    except Exception as e:
        logger.error("Failed to initialize RecipeEngine: %s", e)
        sys.exit(1)

    # 2. Extract video links
    videos = []
    if target_url:
        resolved = resolve_playlist_url(target_url)
        logger.info("Checking playlist / target URL: %s", resolved)
        if "/video/" in resolved:
            vid_id = engine._ingester._extract_video_id(resolved)
            videos = [{"id": vid_id or "unknown", "url": resolved}]
        elif resolved and resolved != "https://www.tiktok.com/?_r=1":
            videos = engine._ingester._extract_playlist_links(resolved)

    # If playlist resolution yielded nothing (e.g. expired shortlink), use the curated known recipe list
    if not videos:
        logger.info("Using curated playlist videos list (%d videos)...", len(KNOWN_RECIPE_VIDEOS))
        videos = list(KNOWN_RECIPE_VIDEOS)

    logger.info("Total recipe videos queued: %d", len(videos))

    # 3. Processing loop with checkpointing
    for idx, item in enumerate(videos, start=1):
        vid_id = item["id"]
        v_url = item["url"]
        clean_id = f"tt_{vid_id}" if not vid_id.startswith("tt_") else vid_id

        # Skip if already completed and not force
        if clean_id in completed_ids and not force:
            logger.info("[%d/%d] ALREADY COMPLETED (Skipping): Video ID %s", idx, len(videos), vid_id)
            stats["skipped"] = stats.get("skipped", 0) + 1
            continue

        logger.info("--------------------------------------------------------------------------------")
        logger.info("[%d/%d] PROCESSING: %s", idx, len(videos), v_url)
        logger.info("--------------------------------------------------------------------------------")

        try:
            res = engine.ingest_tiktok_video(v_url, force=force)
            if res is True:
                logger.info("SUCCESS: Recipe '%s' added/updated in database!", vid_id)
                stats["added"] = stats.get("added", 0) + 1
            elif res is None:
                logger.info("SAVED TO MANUAL REVIEW: Recipe '%s' had no usable ingredients.", vid_id)
                stats["not_added"] = stats.get("not_added", 0) + 1
            else:
                logger.info("SKIPPED: Recipe '%s' already up to date.", vid_id)
                stats["skipped"] = stats.get("skipped", 0) + 1

            completed_ids.add(clean_id)
            save_checkpoint(list(completed_ids), None, stats)

            # Polite delay between videos
            time.sleep(2.0)

        except ApiKeyError as api_err:
            logger.error("================================================================================")
            logger.error("  [API ERROR STOP] %s API encountered an error!", api_err.provider)
            logger.error("  Status Code: %s", api_err.status_code)
            logger.error("  Message: %s", api_err.message)
            logger.error("  STOPPED AT RECIPE: ID %s | URL: %s", vid_id, v_url)
            logger.error("================================================================================")

            stopped_info = {
                "recipe_id": vid_id,
                "clean_id": clean_id,
                "url": v_url,
                "provider": api_err.provider,
                "status_code": api_err.status_code,
                "reason": api_err.message,
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            save_checkpoint(list(completed_ids), stopped_info, stats)
            logger.info("Progress saved. When API access is available, run this script again to resume!")
            sys.exit(2)

        except KeyboardInterrupt:
            logger.warning("\n[INTERRUPTED] Processing paused by user.")
            stopped_info = {
                "recipe_id": vid_id,
                "clean_id": clean_id,
                "url": v_url,
                "reason": "Paused by user (KeyboardInterrupt)",
                "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            }
            save_checkpoint(list(completed_ids), stopped_info, stats)
            sys.exit(0)

        except Exception as exc:
            logger.error("Unexpected error on video %s: %s", vid_id, exc)
            stats["errors"] = stats.get("errors", 0) + 1
            save_checkpoint(list(completed_ids), None, stats)

    logger.info("================================================================================")
    logger.info("  ALL RECIPES PROCESSED SUCCESSFULLY!")
    logger.info("  Total: %d | Added: %d | Manual Review: %d | Skipped: %d | Errors: %d",
                len(videos), stats.get("added", 0), stats.get("not_added", 0),
                stats.get("skipped", 0), stats.get("errors", 0))
    logger.info("================================================================================")
    engine.close()


if __name__ == "__main__":
    main()
