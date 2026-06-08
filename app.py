from pathlib import Path
import json
import os
import re
import ssl
import time
import uuid
from urllib import parse, request as urlrequest
from urllib.error import HTTPError, URLError

from flask import abort, Flask, jsonify, redirect, render_template, request, send_file, session, url_for


BASE_DIR = Path(__file__).resolve().parent
ENCOUNTERS_PATH = BASE_DIR / "data" / "questions.json"
POINTS_PER_CORRECT = 10
POINTS_PER_PARTIAL = 5
GIGACHAT_TOKEN_URL = "https://ngw.devices.sberbank.ru:9443/api/v2/oauth"
GIGACHAT_CHAT_URL = "https://gigachat.devices.sberbank.ru/api/v1/chat/completions"
GIGACHAT_TOKEN_CACHE = {"access_token": None, "expires_at": 0}
STOP_WORDS = {
    "это",
    "что",
    "как",
    "для",
    "при",
    "или",
    "его",
    "она",
    "они",
    "оно",
    "был",
    "была",
    "были",
    "есть",
    "через",
    "себя",
    "свой",
    "свои",
    "между",
    "поэтому",
    "также",
}
COMMON_ENDINGS = (
    "иями",
    "ями",
    "ами",
    "ого",
    "ему",
    "ыми",
    "ими",
    "ая",
    "яя",
    "ое",
    "ее",
    "ые",
    "ие",
    "ой",
    "ей",
    "ам",
    "ям",
    "ах",
    "ях",
    "ом",
    "ем",
    "ия",
    "ий",
    "ый",
    "ого",
    "ать",
    "ять",
    "ться",
    "ся",
    "а",
    "я",
    "ы",
    "и",
    "е",
    "у",
    "ю",
)


app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "change-this-key-for-production")


def load_encounters():
    """Load philosopher NPCs from JSON."""
    with ENCOUNTERS_PATH.open("r", encoding="utf-8") as file:
        encounters = json.load(file)

    for index, encounter in enumerate(encounters, start=1):
        encounter.setdefault("id", f"encounter-{index}")
        encounter.setdefault("order", index)
        encounter.setdefault("recommendation", f"Повторите тему: {encounter['topic']}.")
        encounter.setdefault("semantic_rubric", {"correct_min": 1, "partial_min": 1, "points": []})
        encounter.setdefault("map_x", 50)
        encounter.setdefault("map_y", 50)
        encounter.setdefault("building", encounter.get("location", "Локация"))
        encounter.setdefault("entry_x", encounter["map_x"])
        encounter.setdefault("entry_y", encounter["map_y"])
        encounter.setdefault("entry_target_x", encounter["map_x"])
        encounter.setdefault("entry_target_y", encounter["map_y"] + 8)
        encounter.setdefault("hint", "В этой локации пока нет подсказки.")
        for item in encounter.setdefault("hint_objects", []):
            item.setdefault("asset", f"{item['id']}.svg")
            item.setdefault("size", 74)
            item.setdefault("rotate", 0)

    return sorted(encounters, key=lambda item: item["order"])


def encounter_by_id(encounter_id):
    for encounter in load_encounters():
        if encounter["id"] == encounter_id:
            return encounter
    abort(404)


def normalize_text(text):
    """Prepare Russian text for simple keyword matching."""
    text = text.lower().replace("ё", "е")
    text = re.sub(r"[^a-zа-я0-9\s-]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def meaning_terms(text):
    """Return rough word roots for tolerant meaning checks."""
    terms = []
    for word in normalize_text(text).split():
        if len(word) < 3 or word in STOP_WORDS:
            continue

        stem = word
        for ending in COMMON_ENDINGS:
            if stem.endswith(ending) and len(stem) - len(ending) >= 4:
                stem = stem[: -len(ending)]
                break
        terms.append(stem)
    return set(terms)


def terms_overlap(signal_terms, answer_terms):
    overlap = 0
    for signal_term in signal_terms:
        if any(
            answer_term == signal_term
            or answer_term.startswith(signal_term)
            or signal_term.startswith(answer_term)
            for answer_term in answer_terms
        ):
            overlap += 1
    return overlap


def meaning_signal_is_present(signal, normalized_answer, answer_terms):
    """Check whether one possible wording of a meaning point is present."""
    normalized_signal = normalize_text(signal)
    if normalized_signal and normalized_signal in normalized_answer:
        return True

    signal_terms = meaning_terms(signal)
    if not signal_terms:
        return False

    overlap = terms_overlap(signal_terms, answer_terms)
    if len(signal_terms) <= 2:
        return overlap == len(signal_terms)
    return overlap >= 3 or overlap / len(signal_terms) >= 0.6


def evaluate_answer(answer_text, encounter):
    """Evaluate a free-text answer by broad meaning points.

    The UI intentionally shows only the final status: correct, partial, or wrong.
    """
    normalized_answer = normalize_text(answer_text)
    answer_terms = meaning_terms(answer_text)
    covered_points = []
    rubric = encounter.get("semantic_rubric", {})
    points = rubric.get("points", [])

    for point in points:
        signals = point.get("signals", [])
        if any(meaning_signal_is_present(signal, normalized_answer, answer_terms) for signal in signals):
            covered_points.append(point["label"])

    correct_min = rubric.get("correct_min", max(1, len(points) - 1))
    partial_min = rubric.get("partial_min", 1)
    covered_count = len(covered_points)

    if covered_count >= correct_min:
        status = "correct"
        status_label = "Правильно"
    elif covered_count >= partial_min:
        status = "partial"
        status_label = "Частично"
    else:
        status = "wrong"
        status_label = "Неправильно"

    return {
        "status": status,
        "status_label": status_label,
        "is_correct": status == "correct",
        "is_partial": status == "partial",
        "covered_points": covered_points,
        "covered_count": covered_count,
        "total_points": len(points),
        "evaluator": "local",
    }


def status_to_label(status):
    labels = {
        "correct": "Правильно",
        "partial": "Частично",
        "wrong": "Неправильно",
    }
    return labels.get(status, "Неправильно")


def normalize_gigachat_status(raw_text):
    text = normalize_text(raw_text)
    if "част" in text or "part" in text:
        return "partial"
    if "правильно" in text and "неправильно" not in text:
        return "correct"
    if "correct" in text and "incorrect" not in text:
        return "correct"
    return "wrong"


def gigachat_ssl_context():
    if os.environ.get("GIGACHAT_VERIFY_SSL", "1").lower() in {"0", "false", "no"}:
        return ssl._create_unverified_context()
    return None


def get_gigachat_token():
    """Return an access token for GigaChat, or None if API key is not configured."""
    auth_key = os.environ.get("GIGACHAT_AUTH_KEY", "").strip()
    if not auth_key:
        return None

    now = time.time()
    cached_token = GIGACHAT_TOKEN_CACHE.get("access_token")
    if cached_token and GIGACHAT_TOKEN_CACHE.get("expires_at", 0) > now + 60:
        return cached_token

    scope = os.environ.get("GIGACHAT_SCOPE", "GIGACHAT_API_PERS")
    payload = parse.urlencode({"scope": scope}).encode("utf-8")
    req = urlrequest.Request(
        GIGACHAT_TOKEN_URL,
        data=payload,
        method="POST",
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "RqUID": str(uuid.uuid4()),
            "Authorization": f"Basic {auth_key}",
        },
    )

    with urlrequest.urlopen(req, timeout=20, context=gigachat_ssl_context()) as response:
        token_data = json.loads(response.read().decode("utf-8"))

    expires_at = token_data.get("expires_at")
    if expires_at:
        # GigaChat returns milliseconds since epoch.
        expires_at = int(expires_at) / 1000
    else:
        expires_at = now + 25 * 60

    GIGACHAT_TOKEN_CACHE["access_token"] = token_data["access_token"]
    GIGACHAT_TOKEN_CACHE["expires_at"] = expires_at
    return token_data["access_token"]


def build_check_prompt(answer_text, encounter):
    source_context = encounter.get("source_context") or encounter.get("model_answer", "")
    return (
        "Ты проверяешь ответ студента по философии.\n"
        "Оценивай не по ключевым словам, а по смыслу.\n"
        "Студент может отвечать простыми словами.\n"
        "Не требуй точных формулировок из учебника.\n"
        "Используй только фрагмент источника ниже и эталонный смысл вопроса.\n"
        "Не добавляй объяснений, советов и пересказов.\n"
        "Верни только одно слово: Правильно, Частично или Неправильно.\n\n"
        f"Тема: {encounter.get('topic', '')}\n"
        f"Вопрос: {encounter.get('question', '')}\n\n"
        f"Фрагмент источника:\n{source_context}\n\n"
        f"Эталонный смысл:\n{encounter.get('model_answer', '')}\n\n"
        f"Ответ студента:\n{answer_text}\n"
    )


def evaluate_answer_with_gigachat(answer_text, encounter):
    """Ask GigaChat to evaluate meaning. Falls back to local rubric on any issue."""
    try:
        token = get_gigachat_token()
        if not token:
            return evaluate_answer(answer_text, encounter)

        payload = {
            "model": os.environ.get("GIGACHAT_MODEL", "GigaChat"),
            "messages": [
                {
                    "role": "system",
                    "content": "Ты строгий, но справедливый проверяющий ответов по философии.",
                },
                {"role": "user", "content": build_check_prompt(answer_text, encounter)},
            ],
            "temperature": 0,
            "max_tokens": 16,
        }
        req = urlrequest.Request(
            GIGACHAT_CHAT_URL,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {token}",
            },
        )

        with urlrequest.urlopen(req, timeout=30, context=gigachat_ssl_context()) as response:
            data = json.loads(response.read().decode("utf-8"))

        content = data["choices"][0]["message"]["content"]
        status = normalize_gigachat_status(content)
        return {
            "status": status,
            "status_label": status_to_label(status),
            "is_correct": status == "correct",
            "is_partial": status == "partial",
            "covered_points": [],
            "covered_count": 0,
            "total_points": len(encounter.get("semantic_rubric", {}).get("points", [])),
            "evaluator": "gigachat",
        }
    except (HTTPError, URLError, TimeoutError, KeyError, ValueError, OSError):
        return evaluate_answer(answer_text, encounter)


def reset_game():
    session.clear()
    session["score"] = 0
    session["answered"] = 0
    session["correct"] = 0
    session["partial"] = 0
    session["wrong"] = 0
    session["completed_ids"] = []
    session["current_encounter_id"] = None
    session["current_mode"] = "none"
    session["met_current_speaker"] = False
    session["dialogue_phase"] = "none"
    session["mistakes"] = []
    session["answer_log"] = []
    session["hint_ids"] = []
    session["hint_found"] = {}
    session["player_x"] = 8
    session["player_y"] = 82


def ensure_game_started():
    required_keys = (
        "score",
        "completed_ids",
        "answer_log",
        "met_current_speaker",
        "current_mode",
        "dialogue_phase",
        "hint_ids",
        "hint_found",
    )
    if any(key not in session for key in required_keys):
        reset_game()


def calculate_percent(score, answered):
    if answered == 0:
        return 0
    return round(score / (answered * POINTS_PER_CORRECT) * 100)


def calculate_title(percent):
    if percent <= 40:
        return "Начинающий ученик"
    if percent <= 70:
        return "Студент средневекового университета"
    if percent <= 90:
        return "Магистр философии"
    return "Мудрец схоластики"


@app.context_processor
def inject_progress():
    encounters = load_encounters()
    return {
        "global_score": session.get("score", 0),
        "global_answered": session.get("answered", 0),
        "global_correct": session.get("correct", 0),
        "global_partial": session.get("partial", 0),
        "global_total": len(encounters),
        "global_position": len(session.get("completed_ids", [])),
        "global_hints": len(session.get("hint_ids", [])),
    }


@app.get("/")
def index():
    return render_template("index.html")


@app.get("/philosophia.html")
def static_html_game():
    html_path = BASE_DIR / "philosophia.html"
    if not html_path.exists():
        abort(404)
    return send_file(html_path)


@app.post("/start")
def start():
    reset_game()
    return redirect(url_for("game"))


@app.get("/game")
def game():
    ensure_game_started()
    encounters = load_encounters()
    completed_ids = session.get("completed_ids", [])
    hint_ids = session.get("hint_ids", [])
    hint_found = session.get("hint_found", {})
    current_id = session.get("current_encounter_id")
    selected_encounter = encounter_by_id(current_id) if current_id else None

    feedback = session.get("feedback")
    if feedback and (not selected_encounter or feedback.get("encounter_id") != selected_encounter["id"]):
        session.pop("feedback", None)
        feedback = None

    answer_log = {
        item["encounter_id"]: item
        for item in session.get("answer_log", [])
        if "encounter_id" in item
    }

    return render_template(
        "game.html",
        encounters=encounters,
        encounter=selected_encounter,
        completed_ids=completed_ids,
        hint_ids=hint_ids,
        hint_found=hint_found,
        hint_count=len(hint_ids),
        answer_log=answer_log,
        completed_count=len(completed_ids),
        total_steps=len(encounters),
        is_met=session.get("met_current_speaker", False),
        current_mode=session.get("current_mode", "none"),
        dialogue_phase=session.get("dialogue_phase", "none"),
        feedback=feedback,
        form_error=session.pop("form_error", None),
        player_x=session.get("player_x", 8),
        player_y=session.get("player_y", 82),
    )


@app.post("/approach/<encounter_id>")
def approach(encounter_id):
    ensure_game_started()
    encounter = encounter_by_id(encounter_id)
    session["current_encounter_id"] = encounter["id"]
    session["current_mode"] = "philosopher"
    session["met_current_speaker"] = True
    session["dialogue_phase"] = "greeting"
    session["player_x"] = encounter["entry_target_x"]
    session["player_y"] = encounter["entry_target_y"]
    session.pop("hint_return_phase", None)
    session.pop("feedback", None)
    return redirect(url_for("game", _anchor="dialogue"))


@app.post("/hint-location/<encounter_id>")
def hint_location(encounter_id):
    ensure_game_started()
    encounter = encounter_by_id(encounter_id)
    if encounter["id"] in session.get("completed_ids", []):
        return redirect(url_for("game", _anchor="dialogue"))

    session["current_encounter_id"] = encounter["id"]
    session["current_mode"] = "hint"
    session["met_current_speaker"] = False
    session["player_x"] = encounter["entry_target_x"]
    session["player_y"] = encounter["entry_target_y"]
    session.pop("feedback", None)

    if encounter["id"] in session.get("hint_ids", []):
        session["dialogue_phase"] = "hint_done"
    else:
        hint_found = session.get("hint_found", {})
        hint_found[encounter["id"]] = hint_found.get(encounter["id"], [])
        session["hint_found"] = hint_found
        session["hint_return_phase"] = "hint_location"
        session["dialogue_phase"] = "hint"

    return redirect(url_for("game", _anchor="dialogue"))


@app.post("/ask-question")
def ask_question():
    ensure_game_started()
    if session.get("current_encounter_id"):
        session["dialogue_phase"] = "question"
    return redirect(url_for("game", _anchor="dialogue"))


@app.post("/start-hint")
def start_hint():
    ensure_game_started()
    current_id = session.get("current_encounter_id")
    if not current_id or not session.get("met_current_speaker", False):
        return redirect(url_for("game"))

    encounter = encounter_by_id(current_id)
    if encounter["id"] in session.get("completed_ids", []):
        return redirect(url_for("game", _anchor="dialogue"))

    if encounter["id"] in session.get("hint_ids", []):
        return redirect(url_for("game", _anchor="dialogue"))

    hint_found = session.get("hint_found", {})
    hint_found[encounter["id"]] = hint_found.get(encounter["id"], [])
    session["hint_found"] = hint_found
    session["hint_return_phase"] = session.get("dialogue_phase", "greeting")
    session["current_mode"] = "hint"
    session["dialogue_phase"] = "hint"
    return redirect(url_for("game", _anchor="dialogue"))


@app.post("/find-object/<encounter_id>/<object_id>")
def find_object(encounter_id, object_id):
    ensure_game_started()
    current_id = session.get("current_encounter_id")
    if current_id != encounter_id or session.get("dialogue_phase") != "hint":
        return redirect(url_for("game", _anchor="dialogue"))

    encounter = encounter_by_id(encounter_id)
    allowed_objects = {item["id"] for item in encounter.get("hint_objects", [])}
    if object_id not in allowed_objects:
        abort(404)

    if encounter_id in session.get("hint_ids", []):
        return redirect(url_for("game", _anchor="dialogue"))

    hint_found = session.get("hint_found", {})
    found_objects = hint_found.get(encounter_id, [])
    if object_id not in found_objects:
        found_objects.append(object_id)
        hint_found[encounter_id] = found_objects
        session["hint_found"] = hint_found

    if len(found_objects) >= len(allowed_objects):
        hint_ids = session.get("hint_ids", [])
        if encounter_id not in hint_ids:
            hint_ids.append(encounter_id)
            session["hint_ids"] = hint_ids

        return_phase = session.pop("hint_return_phase", "question")
        if return_phase == "hint_location":
            session["current_mode"] = "hint"
            session["met_current_speaker"] = False
            session["dialogue_phase"] = "hint_done"
            return redirect(url_for("game", _anchor="dialogue"))

        if return_phase not in ("greeting", "question"):
            return_phase = "greeting"
        session["current_mode"] = "philosopher"
        session["met_current_speaker"] = True
        session["dialogue_phase"] = return_phase

    return redirect(url_for("game", _anchor="dialogue"))


@app.post("/answer")
def answer():
    ensure_game_started()
    current_id = session.get("current_encounter_id")
    if not current_id or not session.get("met_current_speaker", False):
        return redirect(url_for("game"))

    encounter = encounter_by_id(current_id)
    if session.get("dialogue_phase") != "question":
        return redirect(url_for("game", _anchor="dialogue"))

    if encounter["id"] in session.get("completed_ids", []):
        return redirect(url_for("game", _anchor="dialogue"))

    answer_text = request.form.get("answer_text", "").strip()
    if len(answer_text) < 3:
        session["form_error"] = "Напишите ответ хотя бы несколькими словами."
        return redirect(url_for("game", _anchor="dialogue"))

    evaluation = evaluate_answer_with_gigachat(answer_text, encounter)
    status = evaluation["status"]
    is_correct = evaluation["is_correct"]

    if is_correct:
        session["score"] += POINTS_PER_CORRECT
        session["correct"] += 1
    elif status == "partial":
        session["score"] += POINTS_PER_PARTIAL
        session["partial"] = session.get("partial", 0) + 1
    else:
        session["wrong"] = session.get("wrong", 0) + 1
        mistakes = session.get("mistakes", [])
        mistakes.append(encounter["recommendation"])
        session["mistakes"] = mistakes

    session["answered"] += 1

    completed_ids = session.get("completed_ids", [])
    if encounter["id"] not in completed_ids:
        completed_ids.append(encounter["id"])
        session["completed_ids"] = completed_ids

    answer_log = session.get("answer_log", [])
    answer_log.append(
        {
            "encounter_id": encounter["id"],
            "speaker": encounter["speaker"],
            "topic": encounter["topic"],
            "answer": answer_text,
            "status": status,
            "status_label": evaluation["status_label"],
            "is_correct": is_correct,
        }
    )
    session["answer_log"] = answer_log

    session["feedback"] = {
        "encounter_id": encounter["id"],
        "status": status,
        "status_label": evaluation["status_label"],
        "is_correct": is_correct,
        "is_partial": evaluation["is_partial"],
        "answer_text": answer_text,
        "score_awarded": POINTS_PER_CORRECT if is_correct else (POINTS_PER_PARTIAL if status == "partial" else 0),
        "evaluator": evaluation.get("evaluator", "local"),
    }
    return redirect(url_for("game", _anchor="dialogue"))


@app.post("/api/check-answer")
def api_check_answer():
    data = request.get_json(silent=True) or {}
    encounter_id = data.get("encounter_id", "")
    answer_text = (data.get("answer_text") or "").strip()

    if len(answer_text) < 3:
        return jsonify({"status": "wrong", "status_label": "Неправильно", "points": 0})

    encounter = encounter_by_id(encounter_id)
    evaluation = evaluate_answer_with_gigachat(answer_text, encounter)
    status = evaluation["status"]
    points = POINTS_PER_CORRECT if status == "correct" else (POINTS_PER_PARTIAL if status == "partial" else 0)
    return jsonify(
        {
            "status": status,
            "status_label": evaluation["status_label"],
            "points": points,
            "evaluator": evaluation.get("evaluator", "local"),
        }
    )


@app.post("/close-dialogue")
def close_dialogue():
    ensure_game_started()
    session["current_encounter_id"] = None
    session["current_mode"] = "none"
    session["met_current_speaker"] = False
    session["dialogue_phase"] = "none"
    session.pop("hint_return_phase", None)
    session.pop("feedback", None)
    if len(session.get("completed_ids", [])) >= len(load_encounters()):
        return redirect(url_for("final"))
    return redirect(url_for("game"))


@app.post("/next")
def next_encounter():
    return redirect(url_for("close_dialogue"), code=307)


@app.get("/final")
def final():
    ensure_game_started()
    encounters = load_encounters()
    percent = calculate_percent(session["score"], session["answered"])
    recommendations = list(dict.fromkeys(session.get("mistakes", [])))

    if not recommendations and session["answered"] > 0:
        recommendations = [
            "Материал усвоен хорошо. Для закрепления попробуйте открыть карту заново и пройти философов в другом порядке."
        ]
    elif session["answered"] == 0:
        recommendations = ["Откройте карту и поговорите хотя бы с одним философом."]

    return render_template(
        "final.html",
        score=session["score"],
        answered=session["answered"],
        correct=session["correct"],
        partial=session.get("partial", 0),
        wrong=session.get("wrong", 0),
        percent=percent,
        title=calculate_title(percent),
        recommendations=recommendations,
        answer_log=session.get("answer_log", []),
        total_steps=len(encounters),
    )


@app.get("/levels")
def old_levels_redirect():
    return redirect(url_for("game"))


@app.get("/question")
def old_question_redirect():
    return redirect(url_for("game"))


@app.get("/result/<int:_level>")
def old_result_redirect(_level):
    return redirect(url_for("final"))


@app.post("/reset")
def reset():
    reset_game()
    return redirect(url_for("index"))


if __name__ == "__main__":
    app.run(debug=True)
