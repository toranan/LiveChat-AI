from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path

from .ai_labeler import label_chat_batch_with_gemini, load_env_file
from .banhub_scraper import import_streamer
from .chat_filter import should_skip
from .chat_ingest import collect_websocket_events, load_events_from_file, probe_soop_events
from .db import init_db, insert_chat_event, insert_highlight, list_highlights, update_highlight_status
from .detector import DetectorConfig, detect_highlights
from .hls import extract_hls_window
from .live import LivePipelineConfig, run_live_pipeline
from .local_labeler import label_chat_locally
from .moderation_db import (
    count_labels,
    init_moderation_db,
    insert_labeled_message,
    labeled_message_exists,
    mark_raw_chat_ai_labeled,
)
from .moderation_pipeline import ModerationConfig, run_moderation_pipeline, train_moderation_model
from .moderation_pipeline import _insert_training_label
from .models import ChatEvent
from .render import render_vertical
from .soop import resolve_soop_live_endpoints
from .subtitle import burn_subtitles, generate_srt_with_whisper
from .youtube import (
    detect_audio_peak_candidates,
    download_youtube_video,
    extract_local_video_window,
    extract_most_replayed_markers,
    extract_ytinitialdata,
    fetch_youtube_html,
    probe_media_duration,
    select_replay_candidates,
)


def cmd_init_db(args: argparse.Namespace) -> None:
    args.db.parent.mkdir(parents=True, exist_ok=True)
    init_db(args.db)
    print(f"DB initialized: {args.db}")


def cmd_detect_file(args: argparse.Namespace) -> None:
    init_db(args.db)
    events = load_events_from_file(args.chat_file)

    for event in events:
        insert_chat_event(args.db, event)

    config = DetectorConfig(window_sec=args.window, threshold=args.threshold, cooldown_sec=args.cooldown)
    highlights = detect_highlights(events, config)
    for hl in highlights:
        insert_highlight(args.db, hl)

    print(f"Loaded events: {len(events)}")
    print(f"Detected highlights: {len(highlights)}")


def cmd_detect_websocket(args: argparse.Namespace) -> None:
    init_db(args.db)
    ws_url = args.ws_url
    chat_no = ""
    ftk = ""
    if args.broadcast_url:
        resolved = resolve_soop_live_endpoints(args.broadcast_url)
        ws_url = resolved.ws_url
        chat_no = resolved.chat_no
        ftk = resolved.ftk
        print(f"Resolved SOOP websocket: {ws_url}")
    elif not ws_url:
        raise ValueError("Provide either --ws-url or --broadcast-url")

    events = asyncio.run(collect_websocket_events(ws_url, args.collect_seconds, chat_no=chat_no, ftk=ftk))
    for event in events:
        insert_chat_event(args.db, event)

    config = DetectorConfig(window_sec=args.window, threshold=args.threshold, cooldown_sec=args.cooldown)
    highlights = detect_highlights(events, config)
    for hl in highlights:
        insert_highlight(args.db, hl)

    print(f"Collected events: {len(events)}")
    print(f"Detected highlights: {len(highlights)}")


def cmd_list_highlights(args: argparse.Namespace) -> None:
    rows = list_highlights(args.db, status=args.status, limit=args.limit)
    if not rows:
        print("No highlights found")
        return

    for row in rows:
        print(f"id={row['id']} ts={row['event_ts']:.2f} score={row['score']:.2f} status={row['status']}")


def cmd_extract_chunk(args: argparse.Namespace) -> None:
    start = max(0.0, args.event_ts - args.pre_sec)
    end = args.event_ts + args.post_sec
    clip = extract_hls_window(args.m3u8_url, start, end, args.output)
    print(f"Extracted clip: {clip}")


def cmd_render_vertical(args: argparse.Namespace) -> None:
    render_vertical(
        args.input_video,
        args.output_video,
        cam_video=args.cam_video,
        width=args.width,
        height=args.height,
        cam_ratio=args.cam_ratio,
        title=args.title,
        layout=args.layout,
    )
    print(f"Rendered vertical: {args.output_video}")


def cmd_subtitle(args: argparse.Namespace) -> None:
    srt = generate_srt_with_whisper(
        input_video=args.input_video,
        output_srt=args.output_srt,
        model=args.whisper_model,
        language=args.whisper_lang,
        whisper_cmd=args.whisper_cmd,
        transcription_mode=args.transcription_mode,
        log_fn=print,
    )
    out = burn_subtitles(args.input_video, srt, args.output_video, subtitle_style=args.subtitle_style)
    print(f"Generated subtitles: {srt}")
    print(f"Burned video: {out}")


def cmd_run_mvp(args: argparse.Namespace) -> None:
    args.output_dir.mkdir(parents=True, exist_ok=True)
    init_db(args.db)

    events: list[ChatEvent] = load_events_from_file(args.chat_file)
    for event in events:
        insert_chat_event(args.db, event)

    config = DetectorConfig(window_sec=args.window, threshold=args.threshold, cooldown_sec=args.cooldown)
    detected = detect_highlights(events, config)
    for item in detected:
        insert_highlight(args.db, item)

    print(f"Detected highlights: {len(detected)}")
    highlights = list_highlights(args.db, status="new", limit=args.max_clips)
    if not highlights:
        print("No new highlights to process")
        return

    raw_dir = args.output_dir / "raw"
    vertical_dir = args.output_dir / "vertical"
    srt_dir = args.output_dir / "srt"
    final_dir = args.output_dir / "final"
    transcription_enabled = args.transcription_mode != "none"

    for row in highlights:
        highlight_id = int(row["id"])
        event_ts = float(row["event_ts"])

        try:
            raw_path = raw_dir / f"clip_{highlight_id}.mp4"
            vertical_path = vertical_dir / f"clip_{highlight_id}.mp4"
            srt_path = srt_dir / f"clip_{highlight_id}.srt"
            final_path = final_dir / f"clip_{highlight_id}.mp4"

            start = max(0.0, event_ts - args.pre_sec)
            end = event_ts + args.post_sec
            extract_hls_window(args.m3u8_url, start, end, raw_path)
            render_vertical(raw_path, vertical_path, cam_video=args.cam_video, title=args.title)
            if transcription_enabled:
                generate_srt_with_whisper(
                    input_video=vertical_path,
                    output_srt=srt_path,
                    model=args.whisper_model,
                    language=args.whisper_lang,
                    whisper_cmd=args.whisper_cmd,
                    transcription_mode=args.transcription_mode,
                    log_fn=lambda message: print(f"[highlight #{highlight_id}] {message}"),
                )
                burn_subtitles(vertical_path, srt_path, final_path, subtitle_style=args.subtitle_style)
                out_path = final_path
            else:
                print(f"[highlight #{highlight_id}] transcript generation disabled (transcription_mode=none)")
                out_path = vertical_path

            update_highlight_status(args.db, highlight_id, "done")
            print(f"[done] highlight #{highlight_id} -> {out_path}")
        except Exception as exc:
            update_highlight_status(args.db, highlight_id, "failed")
            print(f"[failed] highlight #{highlight_id}: {exc}")


def cmd_live_mvp(args: argparse.Namespace) -> None:
    ws_url = args.ws_url
    m3u8_url = args.m3u8_url
    chat_no = ""
    ftk = ""
    if args.broadcast_url:
        resolved = resolve_soop_live_endpoints(args.broadcast_url)
        ws_url = resolved.ws_url
        m3u8_url = resolved.m3u8_url
        chat_no = resolved.chat_no
        ftk = resolved.ftk
        print(f"Resolved SOOP broadcast: bj_id={resolved.bj_id} broad_no={resolved.broad_no}")
        print(f"Resolved ws_url: {ws_url}")
        print(f"Resolved m3u8_url: {m3u8_url}")
    elif not ws_url or not m3u8_url:
        raise ValueError("Provide either --broadcast-url or both --ws-url and --m3u8-url")

    config = LivePipelineConfig(
        ws_url=ws_url,
        m3u8_url=m3u8_url,
        output_dir=args.output_dir,
        chat_no=chat_no,
        ftk=ftk,
        max_clips=args.max_clips,
        run_seconds=args.run_seconds,
        window_sec=args.window,
        threshold=args.threshold,
        cooldown_sec=args.cooldown,
        pre_sec=args.pre_sec,
        post_sec=args.post_sec,
        trigger_delay_sec=args.trigger_delay_sec,
        title=args.title,
        with_subtitle=args.with_subtitle and args.transcription_mode != "none",
        subtitle_style=args.subtitle_style,
        whisper_model=args.whisper_model,
        whisper_lang=args.whisper_lang,
        whisper_cmd=args.whisper_cmd,
        transcription_mode=args.transcription_mode,
    )
    outputs = run_live_pipeline(config)
    if not outputs:
        print("No live clips generated")
        return
    for path in outputs:
        print(f"[done] {path}")


def cmd_youtube_mvp(args: argparse.Namespace) -> None:
    args.output_dir.mkdir(parents=True, exist_ok=True)
    input_dir = args.output_dir / "input"
    raw_dir = args.output_dir / "raw"
    vertical_dir = args.output_dir / "vertical"
    srt_dir = args.output_dir / "srt"
    final_dir = args.output_dir / "final"

    markers = []
    if args.strategy in {"auto", "most_replayed"}:
        try:
            html = fetch_youtube_html(args.youtube_url)
            data = extract_ytinitialdata(html)
            markers = extract_most_replayed_markers(data)
            print(f"Most Replayed markers found: {len(markers)}")
        except Exception as exc:
            print(f"Most Replayed extraction unavailable: {exc}")

    print("Starting YouTube source download")
    source_video = download_youtube_video(
        args.youtube_url,
        input_dir,
        ytdlp_cmd=args.ytdlp_cmd,
        log_fn=lambda message: print(f"[yt-dlp] {message}"),
    )
    duration_sec = probe_media_duration(source_video)
    print(f"Downloaded source: {source_video}")
    print(f"Duration: {duration_sec:.1f}s")
    transcription_enabled = args.transcription_mode != "none"

    candidates = []
    if markers:
        candidates = select_replay_candidates(
            markers,
            duration_sec=duration_sec,
            clip_duration_sec=args.clip_duration_sec,
            max_clips=args.max_clips,
            min_gap_sec=args.candidate_gap_sec,
        )
        print(f"Using Most Replayed candidates: {len(candidates)}")
    if not candidates:
        candidates = detect_audio_peak_candidates(
            source_video,
            clip_duration_sec=args.clip_duration_sec,
            max_clips=args.max_clips,
            min_gap_sec=args.candidate_gap_sec,
        )
        print(f"Using audio peak candidates: {len(candidates)}")

    for idx, candidate in enumerate(candidates, start=1):
        raw_path = raw_dir / f"yt_clip_{idx}.mp4"
        vertical_path = vertical_dir / f"yt_clip_{idx}.mp4"
        srt_path = srt_dir / f"yt_clip_{idx}.srt"
        final_path = final_dir / f"yt_clip_{idx}.mp4"

        extract_local_video_window(source_video, candidate.start_sec, candidate.end_sec, raw_path)
        render_vertical(raw_path, vertical_path, title=args.title, layout="top_title_stack")
        if args.with_subtitle and transcription_enabled:
            generate_srt_with_whisper(
                input_video=vertical_path,
                output_srt=srt_path,
                model=args.whisper_model,
                language=args.whisper_lang,
                whisper_cmd=args.whisper_cmd,
                transcription_mode=args.transcription_mode,
                log_fn=lambda message: print(f"[clip #{idx}] {message}"),
            )
            burn_subtitles(vertical_path, srt_path, final_path, subtitle_style=args.subtitle_style)
            out_path = final_path
        else:
            if args.with_subtitle and not transcription_enabled:
                print(f"[clip #{idx}] transcript generation disabled (transcription_mode=none)")
            out_path = vertical_path
        print(
            f"[done] clip #{idx} -> {out_path} "
            f"(source={candidate.source} peak={candidate.peak_sec:.1f}s score={candidate.score:.2f})"
        )


def cmd_moderate(args: argparse.Namespace) -> None:
    config = ModerationConfig(
        broadcast_url=args.broadcast_url or "",
        ws_url=args.ws_url or "",
        streamer_id=args.streamer_id or "",
        db_path=args.db,
        model_dir=args.model_dir,
        chat_no="",
        ftk="",
        retrain_every_n_bans=args.retrain_every_n_bans,
        ok_to_ng_ratio=args.ok_ratio,
        flag_threshold=args.threshold,
        collect_only=args.collect_only,
        log_fn=print,
    )
    run_moderation_pipeline(config)


def cmd_import_banhub(args: argparse.Namespace) -> None:
    result = import_streamer(args.streamer_id, args.db, log_fn=print)
    counts = count_labels(args.db, args.streamer_id)
    print(
        "labels: "
        f"NG={counts.get(1, 0)} OK={counts.get(0, 0)} "
        f"(imported={result['saved']}, skipped={result['skipped']}, records={result['records']})"
    )


def cmd_import_normal_chat(args: argparse.Namespace) -> None:
    init_moderation_db(args.db)
    events = load_events_from_file(args.chat_file)
    source = args.source or f"normal_file:{args.chat_file.name}"
    saved = 0
    skipped = 0

    for event in events:
        if args.limit and saved >= args.limit:
            break
        if not args.include_noise and should_skip(event.message):
            skipped += 1
            continue
        if labeled_message_exists(
            args.db,
            streamer_id=args.streamer_id,
            user_id=event.user_id,
            message=event.message,
            label=0,
            source=source,
        ):
            skipped += 1
            continue
        _insert_training_label(
            args.db,
            streamer_id=args.streamer_id,
            user_id=event.user_id,
            message=event.message,
            label=0,
            source=source,
            ts=event.timestamp,
        )
        saved += 1

    counts = count_labels(args.db, args.streamer_id)
    print(f"imported OK labels: saved={saved} skipped={skipped}")
    print(f"labels: NG={counts.get(1, 0)} OK={counts.get(0, 0)}")


def cmd_train_moderation(args: argparse.Namespace) -> None:
    result = train_moderation_model(
        db_path=args.db,
        model_dir=args.model_dir,
        streamer_id=args.streamer_id,
        test_ratio=args.test_ratio,
        ok_to_ng_ratio=args.ok_ratio,
    )
    print(result.message)
    print(
        f"labels selected: NG={result.pos} OK={result.neg} "
        f"(available NG={result.total_pos} OK={result.total_neg}, OK:NG={args.ok_ratio}:1)"
    )
    if result.metrics:
        print(f"eval: {result.metrics}")
    if result.model_path:
        print(f"model: {result.model_path}")
    if not result.ok:
        raise SystemExit(1)


def cmd_prepare_ax_moderation(args: argparse.Namespace) -> None:
    from .ax_moderation import evaluate_tfidf_baseline, prepare_dataset

    output_dir = args.output_dir / args.streamer_id
    prepared = prepare_dataset(
        db_path=args.db,
        streamer_id=args.streamer_id,
        output_dir=output_dir,
        validation_ratio=args.validation_ratio,
        test_ratio=args.test_ratio,
        seed=args.seed,
        same_user_context_size=args.same_user_context,
        global_context_size=args.global_context,
        max_per_group_label=args.max_per_group_label,
    )
    print(f"dataset: {prepared.output_dir}")
    for split, counts in prepared.counts.items():
        print(
            f"{split}: total={counts['total']} allow={counts['allow']} "
            f"caution={counts['caution']} block={counts['block']}"
        )
    print(
        f"dedupe: dropped={prepared.dropped_duplicates} "
        f"conflict_groups={prepared.conflict_groups}"
    )
    baseline = evaluate_tfidf_baseline(prepared.output_dir)
    validation = baseline["validation"]
    test = baseline["test"]
    print(
        f"TF-IDF: validation_macro_f1={validation['macro_f1']:.4f} "
        f"test_macro_f1={test['macro_f1']:.4f}"
    )


def cmd_train_ax_moderation(args: argparse.Namespace) -> None:
    from .ax_moderation import train_ax_model

    result = train_ax_model(
        dataset_dir=args.dataset_dir / args.streamer_id,
        output_dir=args.output_dir / args.streamer_id,
        model_name=args.model,
        cache_dir=args.cache_dir,
        epochs=args.epochs,
        batch_size=args.batch_size,
        learning_rate=args.learning_rate,
        head_learning_rate=args.head_learning_rate,
        max_length=args.max_length,
        gradient_accumulation_steps=args.gradient_accumulation_steps,
        device=args.device,
        seed=args.seed,
        objective=args.objective,
        sampling_power=args.sampling_power,
        class_mix=args.class_mix,
        training_dtype=args.training_dtype,
    )
    print(f"model: {result['model_path']}")
    print(
        f"A.X: validation_macro_f1={result['validation']['macro_f1']:.4f} "
        f"test_macro_f1={result['test']['macro_f1']:.4f}"
    )


def cmd_predict_ax_moderation(args: argparse.Namespace) -> None:
    from .ax_moderation import AXModerationClassifier

    classifier = AXModerationClassifier(args.run_dir, device=args.device)
    result = classifier.predict(args.text)
    print(json.dumps(result, ensure_ascii=False, indent=2))


def cmd_calibrate_ax_binary(args: argparse.Namespace) -> None:
    from .ax_moderation import calibrate_binary_run

    result = calibrate_binary_run(
        run_dir=args.run_dir,
        dataset_dir=args.dataset_dir / args.streamer_id,
        device=args.device,
        batch_size=args.batch_size,
    )
    print(
        f"threshold={result['threshold']:.2f} "
        f"validation_block_f1={result['validation']['per_class']['block']['f1-score']:.4f} "
        f"test_block_f1={result['test']['per_class']['block']['f1-score']:.4f}"
    )


def cmd_replay_ax_moderation(args: argparse.Namespace) -> None:
    from .ax_moderation import replay_ax_model

    result = replay_ax_model(
        run_dir=args.run_dir,
        db_path=args.db,
        streamer_id=args.streamer_id,
        dataset_dir=args.dataset_dir / args.streamer_id,
        device=args.device,
        accuracy_batch_size=args.batch_size,
        microbatch_ms=args.microbatch_ms,
        replay_window_seconds=args.window_seconds,
    )
    accuracy = result["accuracy"]
    replay = result["live_replay"]
    print(
        f"accuracy: macro_f1={accuracy['macro_f1']:.4f} "
        f"throughput={accuracy['messages_per_second']:.1f} msg/s"
    )
    print(
        f"replay: peak={replay['peak_messages_in_one_second']} msg/s "
        f"processed={replay['processing_messages_per_second']:.1f} msg/s "
        f"latency_p95={replay['latency_ms']['p95']:.1f}ms "
        f"queue_max={replay['simulated_queue_delay_ms']['max']:.1f}ms"
    )


def cmd_replay_tfidf_moderation(args: argparse.Namespace) -> None:
    from .ax_moderation import replay_tfidf_model

    result = replay_tfidf_model(
        db_path=args.db,
        streamer_id=args.streamer_id,
        dataset_dir=args.dataset_dir / args.streamer_id,
        accuracy_batch_size=args.batch_size,
        microbatch_ms=args.microbatch_ms,
        replay_window_seconds=args.window_seconds,
        binary=args.binary,
    )
    accuracy = result["accuracy"]
    replay = result["live_replay"]
    print(
        f"accuracy: macro_f1={accuracy['macro_f1']:.4f} "
        f"throughput={accuracy['messages_per_second']:.1f} msg/s"
    )
    print(
        f"replay: peak={replay['peak_messages_in_one_second']} msg/s "
        f"processed={replay['processing_messages_per_second']:.1f} msg/s "
        f"latency_p95={replay['latency_ms']['p95']:.1f}ms "
        f"queue_max={replay['simulated_queue_delay_ms']['max']:.1f}ms"
    )


def cmd_sync_matches(args: argparse.Namespace) -> None:
    from .match_schedule import assign_chat_matches, sync_matches

    sync_matches(args.db, args.streamer_id)
    counts = assign_chat_matches(args.db, args.streamer_id)
    print(f"경기 구간에 연결된 채팅: {sum(counts.values())}")


def cmd_backfill_global_labels(args: argparse.Namespace) -> None:
    import sqlite3

    init_moderation_db(args.db)
    conn = sqlite3.connect(str(args.db))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        """
        SELECT streamer_id, user_id, message, label, source, ts
        FROM labeled_messages
        WHERE streamer_id != 'global'
        ORDER BY id ASC
        """
    ).fetchall()
    conn.close()

    saved = 0
    skipped = 0
    for row in rows:
        source = f"{row['source']}:{row['streamer_id']}"
        if labeled_message_exists(
            args.db,
            streamer_id="global",
            user_id=row["user_id"],
            message=row["message"],
            label=int(row["label"]),
            source=source,
        ):
            skipped += 1
            continue
        insert_labeled_message(
            args.db,
            streamer_id="global",
            user_id=row["user_id"],
            message=row["message"],
            label=int(row["label"]),
            source=source,
            ts=float(row["ts"]),
        )
        saved += 1

    counts = count_labels(args.db, "global")
    print(f"global backfill: saved={saved} skipped={skipped}")
    print(f"global labels: NG={counts.get(1, 0)} OK={counts.get(0, 0)}")


def cmd_label_raw_gemini(args: argparse.Namespace) -> None:
    import sqlite3

    load_env_file()
    api_key = os.getenv("GEMINI_API_KEY", "")
    if not api_key:
        raise SystemExit("GEMINI_API_KEY가 필요합니다")
    model = args.model or os.getenv("GEMINI_MODEL", "gemini-2.5-flash")

    init_moderation_db(args.db)
    rules_text = ""
    if args.streamer_id:
        from .moderation_db import get_streamer_rules
        rules_text, _ = get_streamer_rules(args.db, args.streamer_id)

    conn = sqlite3.connect(str(args.db))
    conn.row_factory = sqlite3.Row
    where = ["streamer_id = ?"]
    params: list[object] = [args.streamer_id]
    if args.only_unlabeled:
        where.append("ai_label IS NULL")
    if args.only_manual_unlabeled:
        where.append("label IS NULL")
    if args.min_id:
        where.append("id >= ?")
        params.append(args.min_id)
    if args.max_id:
        where.append("id <= ?")
        params.append(args.max_id)
    if args.contains:
        where.append("message LIKE ?")
        params.append(f"%{args.contains}%")
    params.append(args.limit)
    rows = conn.execute(
        f"""
        SELECT id, streamer_id, user_id, message, ts
        FROM raw_chat_messages
        WHERE {' AND '.join(where)}
        ORDER BY id ASC
        LIMIT ?
        """,
        params,
    ).fetchall()
    conn.close()

    total = len(rows)
    if total == 0:
        print("라벨링할 raw chat 없음")
        return

    counts = {"ok": 0, "ng": 0, "ambiguous": 0}
    promoted = 0
    failed = 0
    for start in range(0, total, args.batch_size):
        batch = [dict(r) for r in rows[start:start + args.batch_size]]
        try:
            labels = label_chat_batch_with_gemini(
                batch,
                rules_text=rules_text,
                model=model,
                api_key=api_key,
            )
        except Exception as exc:
            failed += len(batch)
            print(f"[batch failed] start={start} size={len(batch)} error={exc}")
            continue

        by_id = {item.id: item for item in labels}
        for row in batch:
            item = by_id.get(int(row["id"]))
            if item is None:
                item_label = "ambiguous"
                reason = "Gemini 응답 누락"
            else:
                item_label = item.label
                reason = item.reason
            counts[item_label] += 1
            mark_raw_chat_ai_labeled(args.db, int(row["id"]), item_label, reason)
            if args.promote and item_label in {"ok", "ng"}:
                _insert_training_label(
                    args.db,
                    streamer_id=args.streamer_id,
                    user_id=row["user_id"],
                    message=row["message"],
                    label=1 if item_label == "ng" else 0,
                    source=f"gemini_{item_label}",
                    ts=float(row["ts"]),
                )
                promoted += 1

        done = min(start + args.batch_size, total)
        print(
            f"[gemini-label] {done}/{total} "
            f"ok={counts['ok']} ng={counts['ng']} ambiguous={counts['ambiguous']} promoted={promoted}",
            flush=True,
        )

    print(
        f"done total={total} ok={counts['ok']} ng={counts['ng']} "
        f"ambiguous={counts['ambiguous']} promoted={promoted} failed={failed}"
    )


def cmd_label_raw_local(args: argparse.Namespace) -> None:
    import sqlite3

    init_moderation_db(args.db)
    conn = sqlite3.connect(str(args.db))
    conn.row_factory = sqlite3.Row
    where = ["streamer_id = ?"]
    params: list[object] = [args.streamer_id]
    if args.only_unlabeled:
        where.append("ai_label IS NULL")
    if args.only_manual_unlabeled:
        where.append("label IS NULL")
    sql = f"""
        SELECT id, user_id, message, ts
        FROM raw_chat_messages
        WHERE {' AND '.join(where)}
        ORDER BY id ASC
    """
    if args.limit > 0:
        sql += " LIMIT ?"
        params.append(args.limit)
    rows = conn.execute(sql, params).fetchall()
    conn.close()

    counts = {"ok": 0, "ng": 0, "ambiguous": 0}
    promoted = 0
    for row in rows:
        result = label_chat_locally(row["message"])
        counts[result.label] += 1
        mark_raw_chat_ai_labeled(args.db, int(row["id"]), result.label, result.reason)
        if args.promote and result.label in {"ok", "ng"}:
            _insert_training_label(
                args.db,
                streamer_id=args.streamer_id,
                user_id=row["user_id"],
                message=row["message"],
                label=1 if result.label == "ng" else 0,
                source=f"local_{result.label}",
                ts=float(row["ts"]),
            )
            promoted += 1

    print(
        f"done total={len(rows)} ok={counts['ok']} ng={counts['ng']} "
        f"ambiguous={counts['ambiguous']} promoted={promoted}"
    )


def cmd_probe_soop_mod(args: argparse.Namespace) -> None:
    ws_url = args.ws_url
    chat_no = args.chat_no or ""
    ftk = ""
    if args.broadcast_url:
        resolved = resolve_soop_live_endpoints(args.broadcast_url)
        ws_url = resolved.ws_url
        chat_no = resolved.chat_no
        ftk = resolved.ftk
        print(f"Resolved SOOP broadcast: bj_id={resolved.bj_id} broad_no={resolved.broad_no}", flush=True)
        print(f"Resolved ws_url: {ws_url}", flush=True)
        print(f"Resolved chat_no: {chat_no}", flush=True)
    elif not ws_url or not chat_no:
        raise ValueError("Provide either --broadcast-url or both --ws-url and --chat-no")

    stats = asyncio.run(
        probe_soop_events(
            ws_url,
            seconds=args.seconds,
            chat_no=chat_no,
            ftk=ftk,
            show_raw=args.show_raw,
            summary_only=args.summary_only,
            log_fn=lambda message: print(message, flush=True),
        )
    )
    print("[summary]", flush=True)
    for key in sorted(stats):
        print(f"{key}={stats[key]}", flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="chat-cut", description="Chat velocity based highlight pipeline")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init-db", help="initialize sqlite db")
    p.add_argument("--db", type=Path, default=Path("data/chatcut.db"))
    p.set_defaults(func=cmd_init_db)

    p = sub.add_parser("detect-file", help="detect highlights from NDJSON/JSON chat file")
    p.add_argument("--chat-file", type=Path, required=True)
    p.add_argument("--db", type=Path, default=Path("data/chatcut.db"))
    p.add_argument("--window", type=int, default=12)
    p.add_argument("--threshold", type=float, default=0.9)
    p.add_argument("--cooldown", type=int, default=30)
    p.set_defaults(func=cmd_detect_file)

    p = sub.add_parser("detect-websocket", help="collect websocket chats and detect highlights")
    p.add_argument("--ws-url")
    p.add_argument("--broadcast-url", help="SOOP live page url")
    p.add_argument("--collect-seconds", type=int, default=120)
    p.add_argument("--db", type=Path, default=Path("data/chatcut.db"))
    p.add_argument("--window", type=int, default=12)
    p.add_argument("--threshold", type=float, default=0.9)
    p.add_argument("--cooldown", type=int, default=30)
    p.set_defaults(func=cmd_detect_websocket)

    p = sub.add_parser("list-highlights", help="list highlights from db")
    p.add_argument("--db", type=Path, default=Path("data/chatcut.db"))
    p.add_argument("--status", default=None)
    p.add_argument("--limit", type=int, default=30)
    p.set_defaults(func=cmd_list_highlights)

    p = sub.add_parser("extract-chunk", help="extract [T-pre, T+post] from HLS m3u8")
    p.add_argument("--m3u8-url", required=True)
    p.add_argument("--event-ts", type=float, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--pre-sec", type=float, default=20.0)
    p.add_argument("--post-sec", type=float, default=40.0)
    p.set_defaults(func=cmd_extract_chunk)

    p = sub.add_parser("render-vertical", help="render clip to vertical format")
    p.add_argument("--input-video", type=Path, required=True)
    p.add_argument("--output-video", type=Path, required=True)
    p.add_argument("--cam-video", type=Path, default=None)
    p.add_argument("--width", type=int, default=1080)
    p.add_argument("--height", type=int, default=1920)
    p.add_argument("--cam-ratio", type=float, default=0.35)
    p.add_argument("--title", default=None, help="Hooking title overlay text")
    p.add_argument("--layout", default="crop_fill", choices=["crop_fill", "top_title_stack"])
    p.set_defaults(func=cmd_render_vertical)

    p = sub.add_parser("subtitle", help="generate srt with whisper and burn")
    p.add_argument("--input-video", type=Path, required=True)
    p.add_argument("--output-srt", type=Path, required=True)
    p.add_argument("--output-video", type=Path, required=True)
    p.add_argument("--whisper-model", default="large-v3-turbo")
    p.add_argument("--whisper-lang", default="ko")
    p.add_argument("--whisper-cmd", default="whisper")
    p.add_argument("--transcription-mode", default="whisperx", choices=["whisperx", "fast", "none"])
    p.add_argument("--subtitle-style", default=None, help="Custom subtitle style for FFmpeg")
    p.set_defaults(func=cmd_subtitle)

    p = sub.add_parser("run-mvp", help="run full mvp pipeline")
    p.add_argument("--chat-file", type=Path, required=True)
    p.add_argument("--m3u8-url", required=True)
    p.add_argument("--output-dir", type=Path, default=Path("outputs"))
    p.add_argument("--db", type=Path, default=Path("data/chatcut.db"))
    p.add_argument("--max-clips", type=int, default=3)
    p.add_argument("--window", type=int, default=12)
    p.add_argument("--threshold", type=float, default=0.9)
    p.add_argument("--cooldown", type=int, default=30)
    p.add_argument("--pre-sec", type=float, default=20.0)
    p.add_argument("--post-sec", type=float, default=40.0)
    p.add_argument("--whisper-model", default="large-v3-turbo")
    p.add_argument("--whisper-lang", default="ko")
    p.add_argument("--whisper-cmd", default="whisper")
    p.add_argument("--transcription-mode", default="whisperx", choices=["whisperx", "fast", "none"])
    p.add_argument("--cam-video", type=Path, default=None)
    p.add_argument("--title", default=None, help="Hooking title overlay text")
    p.add_argument("--subtitle-style", default=None, help="Custom subtitle style for FFmpeg")
    p.set_defaults(func=cmd_run_mvp)

    p = sub.add_parser("live-mvp", help="run realtime live highlight clipping")
    p.add_argument("--ws-url", help="websocket url for live chat stream")
    p.add_argument("--m3u8-url", help="live m3u8 playlist url")
    p.add_argument("--broadcast-url", help="SOOP live page url")
    p.add_argument("--output-dir", type=Path, default=Path("outputs_live"))
    p.add_argument("--max-clips", type=int, default=3)
    p.add_argument("--run-seconds", type=int, default=300)
    p.add_argument("--window", type=int, default=12)
    p.add_argument("--threshold", type=float, default=0.9)
    p.add_argument("--cooldown", type=int, default=30)
    p.add_argument("--pre-sec", type=float, default=20.0)
    p.add_argument("--post-sec", type=float, default=40.0)
    p.add_argument(
        "--trigger-delay-sec",
        type=float,
        default=60.0,
        help="wait this many seconds after trigger before cutting clip",
    )
    p.add_argument("--title", default=None, help="Hooking title overlay text")
    p.add_argument("--with-subtitle", action="store_true", help="Enable whisper subtitles")
    p.add_argument("--subtitle-style", default=None, help="Custom subtitle style for FFmpeg")
    p.add_argument("--whisper-model", default="large-v3-turbo")
    p.add_argument("--whisper-lang", default="ko")
    p.add_argument("--whisper-cmd", default="whisper")
    p.add_argument("--transcription-mode", default="whisperx", choices=["whisperx", "fast", "none"])
    p.set_defaults(func=cmd_live_mvp)

    p = sub.add_parser("moderate", help="채팅 자동 모더레이션 (수집 + 학습 + 감지)")
    p.add_argument("--broadcast-url", help="SOOP 방송 URL (예: https://play.sooplive.co.kr/streamerid)")
    p.add_argument("--ws-url", help="직접 WebSocket URL 지정 시 사용")
    p.add_argument("--streamer-id", help="ws-url 직접 지정 시 스트리머 ID 필요")
    p.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    p.add_argument("--model-dir", type=Path, default=Path("models/moderation"))
    p.add_argument("--threshold", type=float, default=0.85, help="차단 판정 임계값 (0~1)")
    p.add_argument("--retrain-every-n-bans", type=int, default=10, help="강퇴/채금 N건마다 재학습")
    p.add_argument("--ok-ratio", type=int, default=5, help="학습 시 NG 1개당 사용할 OK 최대 개수")
    p.add_argument("--collect-only", action="store_true", help="판단 없이 채팅/강퇴 라벨만 수집")
    p.set_defaults(func=cmd_moderate)

    p = sub.add_parser("import-banhub", help="BanHub 과거 SOOP 강퇴 데이터를 NG 라벨로 가져오기")
    p.add_argument("--streamer-id", required=True)
    p.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    p.set_defaults(func=cmd_import_banhub)

    p = sub.add_parser("import-normal-chat", help="NDJSON/JSON 채팅 파일을 OK 라벨로 가져오기")
    p.add_argument("--streamer-id", required=True)
    p.add_argument("--chat-file", type=Path, required=True)
    p.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    p.add_argument("--source", default="", help="라벨 source 값")
    p.add_argument("--limit", type=int, default=0, help="최대 저장 개수, 0이면 제한 없음")
    p.add_argument("--include-noise", action="store_true", help="ㅋㅋ/단문 등 노이즈도 OK로 저장")
    p.set_defaults(func=cmd_import_normal_chat)

    p = sub.add_parser("train-moderation", help="DB 라벨로 스트리머별 로컬 모더레이션 모델 학습")
    p.add_argument("--streamer-id", required=True)
    p.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    p.add_argument("--model-dir", type=Path, default=Path("models/moderation"))
    p.add_argument("--test-ratio", type=float, default=0.2)
    p.add_argument("--ok-ratio", type=int, default=5, help="학습 시 NG 1개당 사용할 OK 최대 개수")
    p.set_defaults(func=cmd_train_moderation)

    p = sub.add_parser("prepare-ax-moderation", help="A.X용 3단계 문맥 데이터셋 생성 + TF-IDF 기준 평가")
    p.add_argument("--streamer-id", required=True)
    p.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    p.add_argument("--output-dir", type=Path, default=Path("data/ax_moderation"))
    p.add_argument("--validation-ratio", type=float, default=0.15)
    p.add_argument("--test-ratio", type=float, default=0.15)
    p.add_argument("--same-user-context", type=int, default=2)
    p.add_argument("--global-context", type=int, default=3)
    p.add_argument("--max-per-group-label", type=int, default=2)
    p.add_argument("--seed", type=int, default=42)
    p.set_defaults(func=cmd_prepare_ax_moderation)

    p = sub.add_parser("train-ax-moderation", help="A.X Encoder 3단계 순서형 모더레이션 모델 학습")
    p.add_argument("--streamer-id", required=True)
    p.add_argument("--dataset-dir", type=Path, default=Path("data/ax_moderation"))
    p.add_argument("--output-dir", type=Path, default=Path("models/ax_moderation"))
    p.add_argument("--cache-dir", type=Path, default=Path("models/huggingface-cache"))
    p.add_argument("--model", default="skt/A.X-Encoder-base")
    p.add_argument("--epochs", type=int, default=4)
    p.add_argument("--batch-size", type=int, default=16)
    p.add_argument("--learning-rate", type=float, default=2e-5)
    p.add_argument("--head-learning-rate", type=float, default=1e-4)
    p.add_argument("--max-length", type=int, default=96)
    p.add_argument("--gradient-accumulation-steps", type=int, default=1)
    p.add_argument("--objective", choices=["multiclass", "binary", "ordinal"], default="multiclass")
    p.add_argument(
        "--sampling-power",
        type=float,
        default=1.0,
        help="0=원분포, 0.5=제곱근 보정, 1=등급별 완전 균형",
    )
    p.add_argument(
        "--class-mix",
        type=float,
        nargs="+",
        metavar="RATIO",
        default=None,
        help="등급별 학습 목표 비율 (3단계: 0.5 0.25 0.25, 이진: 0.5 0.5)",
    )
    p.add_argument("--training-dtype", choices=["float32", "bfloat16"], default="float32")
    p.add_argument("--device", choices=["auto", "cpu", "mps", "cuda"], default="auto")
    p.add_argument("--seed", type=int, default=42)
    p.set_defaults(func=cmd_train_ax_moderation)

    p = sub.add_parser("predict-ax-moderation", help="학습된 A.X 모델로 채팅 한 건 판정")
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--device", choices=["auto", "cpu", "mps", "cuda"], default="auto")
    p.set_defaults(func=cmd_predict_ax_moderation)

    p = sub.add_parser("calibrate-ax-binary", help="검증셋으로 이진 A.X 제재 임계값 보정")
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--streamer-id", required=True)
    p.add_argument("--dataset-dir", type=Path, default=Path("data/ax_moderation"))
    p.add_argument("--batch-size", type=int, default=32)
    p.add_argument("--device", choices=["auto", "cpu", "mps", "cuda"], default="auto")
    p.set_defaults(func=cmd_calibrate_ax_binary)

    p = sub.add_parser("replay-ax-moderation", help="실제 수집 채팅 시간순 재생으로 A.X 정확도·처리량 평가")
    p.add_argument("--run-dir", type=Path, required=True)
    p.add_argument("--streamer-id", required=True)
    p.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    p.add_argument("--dataset-dir", type=Path, default=Path("data/ax_moderation"))
    p.add_argument("--batch-size", type=int, default=32)
    p.add_argument("--microbatch-ms", type=int, default=100)
    p.add_argument("--window-seconds", type=int, default=60)
    p.add_argument("--device", choices=["auto", "cpu", "mps", "cuda"], default="auto")
    p.set_defaults(func=cmd_replay_ax_moderation)

    p = sub.add_parser("replay-tfidf-moderation", help="실제 수집 채팅 시간순 재생으로 TF-IDF 정확도·처리량 평가")
    p.add_argument("--streamer-id", required=True)
    p.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    p.add_argument("--dataset-dir", type=Path, default=Path("data/ax_moderation"))
    p.add_argument("--batch-size", type=int, default=32)
    p.add_argument("--microbatch-ms", type=int, default=100)
    p.add_argument("--window-seconds", type=int, default=60)
    p.add_argument("--binary", action="store_true", help="주의를 제외한 허용/제재 이진 평가")
    p.set_defaults(func=cmd_replay_tfidf_moderation)

    p = sub.add_parser("sync-matches", help="네이버 e스포츠 일정으로 수집 채팅에 경기 정보 연결")
    p.add_argument("--streamer-id", default="aflol")
    p.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    p.set_defaults(func=cmd_sync_matches)

    p = sub.add_parser("backfill-global-labels", help="기존 스트리머별 라벨을 global 데이터셋에 복제")
    p.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    p.set_defaults(func=cmd_backfill_global_labels)

    p = sub.add_parser("label-raw-gemini", help="수집된 raw 채팅을 Gemini로 ok/ng/ambiguous 라벨링")
    p.add_argument("--streamer-id", required=True)
    p.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    p.add_argument("--limit", type=int, default=500)
    p.add_argument("--batch-size", type=int, default=40)
    p.add_argument("--model", default="")
    p.add_argument("--only-unlabeled", action="store_true", default=True)
    p.add_argument("--include-ai-labeled", dest="only_unlabeled", action="store_false")
    p.add_argument("--only-manual-unlabeled", action="store_true", default=True)
    p.add_argument("--include-manual-labeled", dest="only_manual_unlabeled", action="store_false")
    p.add_argument("--min-id", type=int, default=0, help="이 ID 이상만 라벨링")
    p.add_argument("--max-id", type=int, default=0, help="이 ID 이하만 라벨링")
    p.add_argument("--contains", default="", help="특정 문자열을 포함한 raw 채팅만 라벨링")
    p.add_argument("--promote", action="store_true", help="Gemini ok/ng를 학습 라벨로 자동 승격")
    p.set_defaults(func=cmd_label_raw_gemini)

    p = sub.add_parser("label-raw-local", help="수집된 raw 채팅을 로컬 규칙으로 ok/ng/ambiguous 라벨링")
    p.add_argument("--streamer-id", required=True)
    p.add_argument("--db", type=Path, default=Path("data/moderation.db"))
    p.add_argument("--limit", type=int, default=0, help="최대 처리 개수, 0이면 전체")
    p.add_argument("--only-unlabeled", action="store_true", default=True)
    p.add_argument("--include-ai-labeled", dest="only_unlabeled", action="store_false")
    p.add_argument("--only-manual-unlabeled", action="store_true", default=True)
    p.add_argument("--include-manual-labeled", dest="only_manual_unlabeled", action="store_false")
    p.add_argument("--promote", action="store_true", help="로컬 ok/ng를 학습 라벨로 자동 승격")
    p.set_defaults(func=cmd_label_raw_local)

    p = sub.add_parser("probe-soop-mod", help="SOOP 채팅/강퇴/채금 websocket 수신 진단")
    p.add_argument("--broadcast-url", help="SOOP 방송 URL")
    p.add_argument("--ws-url", help="직접 WebSocket URL")
    p.add_argument("--chat-no", default="", help="ws-url 직접 지정 시 CHATNO")
    p.add_argument("--seconds", type=int, default=120)
    p.add_argument("--show-raw", action="store_true", help="파싱 안 된 SOOP frame service code/hex 출력")
    p.add_argument("--summary-only", action="store_true", help="채팅 개별 로그 없이 요약 카운트만 출력")
    p.set_defaults(func=cmd_probe_soop_mod)

    p = sub.add_parser("youtube-mvp", help="generate shorts from a YouTube link")
    p.add_argument("--youtube-url", required=True)
    p.add_argument("--output-dir", type=Path, default=Path("outputs_youtube"))
    p.add_argument("--max-clips", type=int, default=3)
    p.add_argument("--strategy", default="auto", choices=["auto", "most_replayed", "audio_peak"])
    p.add_argument("--clip-duration-sec", type=float, default=45.0)
    p.add_argument("--candidate-gap-sec", type=float, default=30.0)
    p.add_argument("--ytdlp-cmd", default="yt-dlp")
    p.add_argument("--title", default=None, help="Hooking title overlay text")
    p.add_argument("--with-subtitle", action="store_true", help="Enable whisper subtitles")
    p.add_argument("--subtitle-style", default=None, help="Custom subtitle style for FFmpeg")
    p.add_argument("--whisper-model", default="large-v3-turbo")
    p.add_argument("--whisper-lang", default="ko")
    p.add_argument("--whisper-cmd", default="whisper")
    p.add_argument("--transcription-mode", default="whisperx", choices=["whisperx", "fast", "none"])
    p.set_defaults(func=cmd_youtube_mvp)

    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
