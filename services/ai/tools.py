"""
Agentic tool-call dispatcher for Munito AI (dice, memory, web search, sandbox, Forma 3D, audio).
"""

from __future__ import annotations

import json
from typing import Any

from services.dice import DiceParser
from services.media.shazam import identify_track_from_bytes, search_tracks_by_query
from services.voice.avatar_renderer import DEFAULT_AVATAR_ID, render_avatar_video_note
from services.voice.tts import DEFAULT_TTS_VOICE, synthesize_voice_ogg


async def execute_tool_calls(
    service: Any,
    tool_calls: list[dict[str, Any]],
    messages: list[dict[str, Any]],
    chat_id: int | None = None,
    user_id: int | None = None,
    user_name: str | None = None,
    attached_images: list[dict[str, Any]] | None = None,
    attached_files: list[dict[str, Any]] | None = None,
    attached_audio: list[dict[str, Any]] | None = None,
    attached_voices: list[dict[str, Any]] | None = None,
    attached_video_notes: list[dict[str, Any]] | None = None,
    input_audio_bytes: bytes | None = None,
) -> None:
    """Evaluate requested tool calls and append JSON tool responses to `messages`."""
    target_chat_id = chat_id if chat_id is not None else 0

    for tc in tool_calls:
        call_id = tc.get("id") or "call_default"
        func_info = tc.get("function") or {}
        func_name = func_info.get("name")
        raw_args = func_info.get("arguments") or "{}"
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
        except Exception:
            args = {}

        tool_output: dict[str, Any] = {}

        if func_name == "roll_dice":
            expr = str(args.get("expression") or "1d20").strip()
            reason = args.get("reason")
            try:
                roll_res = DiceParser.parse_and_roll(expr)
                crit_label = None
                if roll_res.is_crit_hit:
                    crit_label = "CRITICAL HIT (Natural 20!)"
                elif roll_res.is_crit_fail:
                    crit_label = "CRITICAL FAIL (Natural 1!)"

                tool_output = {
                    "expression": roll_res.normalized_expression,
                    "total": roll_res.total,
                    "constant_modifier": roll_res.constant_modifier,
                    "critical": crit_label,
                    "plain_summary": roll_res.format_plain_text(),
                    "reason": reason,
                }
            except Exception as exc:
                tool_output = {"error": f"Failed to parse or roll dice expression '{expr}': {exc}"}

        elif func_name == "remember_fact":
            category = str(args.get("category") or "fact").strip()
            subject = str(args.get("subject") or "").strip()
            fact = str(args.get("fact") or "").strip()
            if not fact:
                tool_output = {"error": "Missing 'fact' content to remember."}
            else:
                entry, is_new = service.memory_manager.add_memory(
                    chat_id=target_chat_id,
                    content=fact,
                    category=category,
                    subject=subject,
                    participants=user_name or "",
                )
                if category.lower() in ("style", "стиль", "pearl", "перл"):
                    service.memory_manager.record_chat_style(
                        chat_id=target_chat_id,
                        user_name=user_name or "Traveler",
                        phrase=fact,
                        user_id=user_id,
                    )
                tool_output = {
                    "status": "saved" if is_new else "deduplicated_updated",
                    "id": entry.id,
                    "category": entry.category,
                    "subject": entry.subject,
                    "fact": entry.content,
                }

        elif func_name == "update_user_dossier":
            # Backwards-compatible alias for manage_user_dossier
            target_user = str(args.get("user_name") or user_name or "Traveler").strip()
            trait = str(args.get("trait_or_note") or "").strip()
            action = str(args.get("action") or "add").lower()
            matched_uid = (
                user_id if user_name and target_user.lower() == user_name.strip().lower() else None
            )
            dossier = service.memory_manager.update_user_dossier(
                chat_id=target_chat_id,
                user_name=target_user,
                trait_or_note=trait,
                user_id=matched_uid,
                action=action,
            )
            tool_output = {
                "status": "updated" if action == "add" else action,
                "user_name": dossier.display_name,
                "traits": dossier.traits,
            }

        elif func_name == "manage_user_dossier":
            target_user = str(args.get("user_name") or user_name or "Traveler").strip()
            action = str(args.get("action") or "add").lower()
            trait = str(args.get("trait_or_note") or "").strip()
            merge_target = str(args.get("merge_target") or "").strip()

            if action == "merge":
                if not merge_target:
                    tool_output = {"error": "Missing 'merge_target' for merge action."}
                else:
                    dossier = service.memory_manager.merge_user_dossiers(
                        chat_id=target_chat_id,
                        source_name=target_user,
                        target_name=merge_target,
                    )
                    tool_output = {
                        "status": "merged",
                        "user_name": dossier.display_name,
                        "traits": dossier.traits,
                    }
            elif action == "delete":
                success, del_count, rem_traits = service.memory_manager.delete_user_dossier(
                    chat_id=target_chat_id,
                    user_name=target_user,
                    trait_query=trait or None,
                )
                tool_output = {
                    "status": "deleted" if success else "not_found",
                    "user_name": target_user,
                    "deleted_count": del_count,
                    "remaining_traits": rem_traits,
                }
            elif action in ("add", "replace"):
                matched_uid = (
                    user_id
                    if user_name and target_user.lower() == user_name.strip().lower()
                    else None
                )
                dossier = service.memory_manager.update_user_dossier(
                    chat_id=target_chat_id,
                    user_name=target_user,
                    trait_or_note=trait,
                    user_id=matched_uid,
                    action=action,
                )
                tool_output = {
                    "status": "replaced" if action == "replace" else "updated",
                    "user_name": dossier.display_name,
                    "traits": dossier.traits,
                }
            else:
                tool_output = {"error": f"Unknown action: {action}"}

        elif func_name == "forget_fact":
            query = str(args.get("query") or "").strip()
            if not query:
                tool_output = {"error": "Missing 'query' to forget."}
            else:
                removed_memories = service.memory_manager.forget_memory(
                    chat_id=target_chat_id, query=query
                )
                removed_dossier_traits = service.memory_manager.forget_dossier_traits(
                    chat_id=target_chat_id, query=query
                )
                removed_mem0 = await service.mem0_service.forget_memories(
                    chat_id=target_chat_id,
                    query=query,
                    user_id=user_id,
                )
                total_removed = (
                    len(removed_memories) + len(removed_dossier_traits) + len(removed_mem0)
                )
                tool_output = {
                    "status": "deleted" if total_removed > 0 else "not_found",
                    "deleted_count": total_removed,
                    "deleted_memories": [r.content for r in removed_memories],
                    "deleted_mem0_memories": removed_mem0,
                    "deleted_dossier_traits": removed_dossier_traits,
                }

        elif func_name == "search_tavern_archives":
            query = str(args.get("query") or "").strip()
            results = service.memory_manager.search_memories(
                chat_id=target_chat_id,
                query=query,
                top_k=5,
                min_score=0.35,
            )
            dossiers = service.memory_manager.get_user_dossiers(
                chat_id=target_chat_id,
                query_text=query,
                limit=3,
                only_matching=True,
            )
            mem0_hits = await service.mem0_service.search_memories(
                chat_id=target_chat_id,
                query=query,
                user_id=user_id,
                limit=5,
            )
            tool_output = {
                "query": query,
                "memories": [
                    {
                        "category": m.category,
                        "subject": m.subject,
                        "content": m.content,
                        "score": m.score,
                    }
                    for m in results
                ],
                "mem0_memories": mem0_hits,
                "dossiers": [{"user_name": d.display_name, "traits": d.traits} for d in dossiers],
            }

        elif func_name == "web_search":
            query = str(args.get("query") or "").strip()
            raw_max = args.get("max_results", 5)
            try:
                max_res = int(raw_max)
            except (TypeError, ValueError):
                max_res = 5
            tool_output = await service.web_tools.web_search(query=query, max_results=max_res)

        elif func_name == "fetch_url":
            target_url = str(args.get("url") or "").strip()
            tool_output = await service.web_tools.fetch_url(url=target_url)

        elif func_name == "search_images":
            query = str(args.get("query") or "").strip()
            raw_max = args.get("max_results", 5)
            try:
                max_res = int(raw_max)
            except (TypeError, ValueError):
                max_res = 5
            tool_output = await service.web_tools.search_images(query=query, max_results=max_res)

        elif func_name == "attach_image":
            img_url = str(args.get("url") or "").strip()
            caption = str(args.get("caption") or "").strip()
            if not img_url.startswith(("http://", "https://")):
                tool_output = {"error": "Image URL must start with http:// or https://."}
            elif attached_images is not None and len(attached_images) >= 4:
                tool_output = {"error": "Maximum of 4 attached images per reply reached."}
            else:
                if attached_images is not None:
                    attached_images.append({"url": img_url, "caption": caption})
                tool_output = {"status": "attached", "url": img_url}

        elif func_name == "run_python":
            code = str(args.get("code") or "")
            raw_timeout = args.get("timeout", 25)
            try:
                t_sec = int(raw_timeout)
            except (TypeError, ValueError):
                t_sec = 25
            tool_output, gen_images = await service.sandbox_client.execute_python(
                code=code,
                timeout=t_sec,
                session_id=f"chat_{target_chat_id}",
            )
            if attached_images is not None and gen_images:
                for img_bytes, fname in gen_images:
                    if len(attached_images) >= 4:
                        break
                    attached_images.append({"bytes": img_bytes, "filename": fname, "caption": ""})

        elif func_name == "sculta_spec":
            tool_output = await service.sandbox_client.get_sculta_spec()

        elif func_name == "generate_3d_model":
            script = str(args.get("script") or "")
            out_fmt = str(args.get("output_format") or "stl").strip().lower()
            fname = str(args.get("filename") or "model").strip()
            inc_bp = bool(args.get("include_blueprint", False))
            tool_output, prev_images, model_files = await service.sandbox_client.execute_sculta(
                script=script,
                output_format=out_fmt,
                filename=fname,
                include_blueprint=inc_bp,
                session_id=f"chat_{target_chat_id}",
            )
            if attached_images is not None and prev_images:
                for img_bytes, img_name in prev_images:
                    if len(attached_images) >= 4:
                        break
                    attached_images.append(
                        {"bytes": img_bytes, "filename": img_name, "caption": ""}
                    )
            if attached_files is not None and model_files:
                for file_bytes, file_name in model_files:
                    if len(attached_files) >= 4:
                        break
                    attached_files.append({"bytes": file_bytes, "filename": file_name})

        elif func_name == "reset_sandbox":
            tool_output = await service.sandbox_client.reset_workspace(
                session_id=f"chat_{target_chat_id}"
            )

        elif func_name == "send_audio":
            audio_query = str(args.get("query") or "").strip()
            audio_caption = str(args.get("caption") or "").strip()
            if not audio_query:
                tool_output = {"error": "Missing 'query' for send_audio."}
            elif attached_audio is not None and len(attached_audio) >= 2:
                tool_output = {"error": "Maximum of 2 audio tracks per reply reached."}
            else:
                tool_output, audio_item = await service.web_tools.search_and_download_audio(
                    query=audio_query
                )
                if audio_item and attached_audio is not None:
                    if audio_caption:
                        audio_item["caption"] = audio_caption
                    attached_audio.append(audio_item)

        elif func_name == "send_voice":
            voice_text = str(args.get("text") or "").strip()
            voice_rate = str(args.get("rate") or "+0%").strip()
            voice_pitch = str(args.get("pitch") or "+0Hz").strip()
            if not voice_text:
                tool_output = {"error": "Missing 'text' for send_voice."}
            elif attached_voices is not None and len(attached_voices) >= 2:
                tool_output = {"error": "Maximum of 2 voice messages per reply reached."}
            else:
                target_voice = DEFAULT_TTS_VOICE
                if chat_id is not None:
                    try:
                        cfg = await service.get_chat_config(chat_id)
                        if cfg and cfg.tts_voice:
                            target_voice = cfg.tts_voice
                    except Exception:
                        pass
                try:
                    ogg_bytes = await synthesize_voice_ogg(
                        voice_text,
                        voice=target_voice,
                        rate=voice_rate,
                        pitch=voice_pitch,
                    )
                    if attached_voices is not None:
                        attached_voices.append(
                            {"bytes": ogg_bytes, "filename": "voice.ogg", "voice": target_voice}
                        )
                    tool_output = {
                        "status": "attached",
                        "voice": target_voice,
                        "bytes": len(ogg_bytes),
                        "note": "Voice message has been synthesized and attached to be sent to the Telegram chat.",
                    }
                except Exception as exc:
                    tool_output = {"error": f"Voice synthesis failed: {exc}"}

        elif func_name == "send_video_note":
            circle_text = str(args.get("text") or "").strip()
            circle_emotion = str(args.get("emotion") or "").strip().lower() or None
            circle_rate = str(args.get("rate") or "+0%").strip()
            circle_pitch = str(args.get("pitch") or "+0Hz").strip()
            if not circle_text:
                tool_output = {"error": "Missing 'text' for send_video_note."}
            elif attached_video_notes is not None and len(attached_video_notes) >= 1:
                tool_output = {"error": "Maximum of 1 animated video circle per reply reached."}
            else:
                target_voice = DEFAULT_TTS_VOICE
                target_avatar = DEFAULT_AVATAR_ID
                if chat_id is not None:
                    try:
                        cfg = await service.get_chat_config(chat_id)
                        if cfg:
                            if cfg.tts_voice:
                                target_voice = cfg.tts_voice
                            if cfg.avatar_id:
                                target_avatar = cfg.avatar_id
                    except Exception:
                        pass
                try:
                    mp4_bytes, dur_sec = await render_avatar_video_note(
                        circle_text,
                        voice=target_voice,
                        avatar_id=target_avatar,
                        emotion=circle_emotion,
                        rate=circle_rate,
                        pitch=circle_pitch,
                    )
                    if attached_video_notes is not None:
                        attached_video_notes.append(
                            {
                                "bytes": mp4_bytes,
                                "filename": "circle.mp4",
                                "duration": dur_sec,
                                "avatar_id": target_avatar,
                                "voice": target_voice,
                            }
                        )
                    tool_output = {
                        "status": "attached",
                        "avatar_id": target_avatar,
                        "voice": target_voice,
                        "duration_seconds": dur_sec,
                        "note": "Animated 2.5D video note (circle) has been rendered and attached to be sent to the Telegram chat.",
                    }
                except Exception as exc:
                    tool_output = {"error": f"Video note rendering failed: {exc}"}

        elif func_name == "identify_music":
            text_query = str(args.get("query") or "").strip()
            if text_query:
                tool_output = await search_tracks_by_query(text_query, limit=5)
            elif not input_audio_bytes:
                tool_output = {
                    "matched": False,
                    "error": "No audio track attached and no search 'query' provided.",
                }
            else:
                raw_off = args.get("start_offset_sec", 0.0)
                try:
                    offset_sec = max(0.0, float(raw_off))
                except (TypeError, ValueError):
                    offset_sec = 0.0
                tool_output = await identify_track_from_bytes(
                    input_audio_bytes,
                    start_offset_sec=offset_sec,
                )

        elif func_name == "manage_subscriptions":
            from services.media.subscriptions import resolve_subscription_target
            from utils.proxy import bot_proxy

            sub_action = str(args.get("action") or "list").strip().lower()
            target_str = str(args.get("target") or "").strip()
            dl_extras = getattr(bot_proxy, "dl_extras", None)
            if dl_extras is None:
                tool_output = {"error": "Subscriptions service is unavailable."}
            elif sub_action == "list":
                subs = await dl_extras.list_subscriptions(target_chat_id)
                tool_output = {
                    "count": len(subs),
                    "subscriptions": [
                        {
                            "id": s.sub_id,
                            "platform": s.platform,
                            "channel_name": s.channel_name,
                            "feed_url": s.feed_url,
                        }
                        for s in subs
                    ],
                }
            elif sub_action == "unsubscribe":
                if not target_str:
                    tool_output = {"error": "Missing 'target' (subscription ID or channel name)."}
                else:
                    removed = await dl_extras.remove_subscription(target_chat_id, target_str)
                    tool_output = {
                        "status": "unsubscribed" if removed else "not_found",
                        "target": target_str,
                    }
            elif sub_action == "subscribe":
                if not target_str:
                    tool_output = {"error": "Missing 'target' (YouTube/TikTok URL or @handle)."}
                else:
                    resolved = await resolve_subscription_target(target_str)
                    if resolved is None:
                        tool_output = {
                            "status": "error",
                            "error": f"Could not resolve YouTube or TikTok channel from '{target_str}'.",
                        }
                    else:
                        platform, channel_id, channel_name, feed_url, last_item_id = resolved
                        sub = await dl_extras.add_subscription(
                            chat_id=target_chat_id,
                            platform=platform,
                            channel_id=channel_id,
                            channel_name=channel_name,
                            feed_url=feed_url,
                            last_item_id=last_item_id,
                        )
                        tool_output = {
                            "status": "subscribed",
                            "sub_id": sub.sub_id,
                            "platform": sub.platform,
                            "channel_name": sub.channel_name,
                            "feed_url": sub.feed_url,
                            "note": "Chat will now automatically receive notifications when new videos are posted.",
                        }
            else:
                tool_output = {"error": f"Unknown manage_subscriptions action: {sub_action}"}
        else:
            continue

        if getattr(service, "chat_logger", None):
            service.chat_logger.log_tool(target_chat_id, str(func_name), args, tool_output)

        messages.append(
            {
                "role": "tool",
                "tool_call_id": call_id,
                "name": func_name,
                "content": json.dumps(tool_output, ensure_ascii=False),
            }
        )
