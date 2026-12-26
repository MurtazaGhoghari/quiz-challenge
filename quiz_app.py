import streamlit as st
import requests
import html
import random
import time
import json
import hashlib
from datetime import datetime, date, timezone, timedelta
from supabase import create_client

# ============================================================
# QUIZ CHALLENGE — expanded single-file Streamlit application
# ============================================================
# Required secrets:
# [auth]
# redirect_uri = "http://localhost:8501/oauth2callback"
# cookie_secret = "..."
# client_id = "..."
# client_secret = "..."
# server_metadata_url = "https://accounts.google.com/.well-known/openid-configuration"
#
# [supabase]
# url = "https://....supabase.co"
# service_role_key = "..."
#
# [app]
# admin_email = "your-google-email@example.com"
#
# Keep secrets.toml private. Never commit it to a public repository.

st.set_page_config(page_title="Quiz Challenge", page_icon="🏆", layout="wide")
st.markdown("""<style>
.hero-title{font-size:clamp(2rem,5vw,3.2rem);font-weight:850;background:linear-gradient(90deg,#7c3aed,#2563eb,#06b6d4,#7c3aed);background-size:250% auto;color:transparent;-webkit-background-clip:text;background-clip:text;animation:shine 6s linear infinite}
@keyframes shine{to{background-position:250% center}}
div.stButton>button{border-radius:13px;font-weight:650;transition:transform .16s,box-shadow .16s}
div.stButton>button:hover{transform:translateY(-2px);box-shadow:0 8px 24px #6475df33}
[data-testid="stMetric"]{background:rgba(120,130,255,.07);border:1px solid #818cf833;padding:14px;border-radius:16px}
.quiz-panel{border:1px solid #818cf855;border-radius:18px;padding:18px;background:linear-gradient(135deg,#7c3aed14,#2563eb0d);animation:popin .35s ease-out}
@keyframes popin{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:translateY(0)}}
</style>""", unsafe_allow_html=True)

CATEGORIES = {
    "Any Category": 0, "General Knowledge": 9, "Books": 10, "Film": 11,
    "Music": 12, "Science & Nature": 17, "Computers": 18,
    "Mathematics": 19, "Sports": 21, "Geography": 22,
    "History": 23, "Animals": 27
}
POINTS = [(5, 100), (10, 80), (15, 60), (20, 40), (10**9, 20)]
BADGES = [
    ("first_quiz", "First Steps", "Complete your first quiz", 1),
    ("five_quizzes", "Getting Serious", "Complete 5 quizzes", 5),
    ("ten_quizzes", "Quiz Regular", "Complete 10 quizzes", 10),
    ("hundred_correct", "Brain Power", "Answer 100 questions correctly", 100),
    ("high_score", "High Scorer", "Score 400 or more in one quiz", 400),
]

@st.cache_resource
def db_client():
    return create_client(st.secrets["supabase"]["url"], st.secrets["supabase"]["service_role_key"])

def db():
    return db_client()

def is_logged_in():
    try:
        return bool(st.user.is_logged_in)
    except Exception:
        return False

def current_identity():
    if not is_logged_in():
        return None, "Guest", None
    return st.user["sub"], st.user.get("name", "Player"), st.user.get("email")


def enforce_one_day_signin_expiry(user_id):
    """Log a player out after the configured period without visiting the app."""
    if not user_id:
        return

    now = datetime.now(timezone.utc)
    cache_key = f"auth_activity_checked_{user_id}"
    last_check = st.session_state.get(cache_key)

    # Avoid querying Supabase on every Streamlit rerun.
    if isinstance(last_check, datetime) and (now - last_check).total_seconds() < 60:
        return

    activity = db().table("auth_activity").select("last_active_at").eq(
        "user_id", user_id
    ).limit(1).execute().data or []

    if activity:
        saved_value = activity[0].get("last_active_at")
        if saved_value:
            last_active = datetime.fromisoformat(saved_value.replace("Z", "+00:00"))
            if last_active.tzinfo is None:
                last_active = last_active.replace(tzinfo=timezone.utc)

            # TEMPORARY TEST: one minute. Change to timedelta(days=1) after testing.
            if now - last_active >= timedelta(minutes=1):
                # Refresh the record before logout so the next Google sign-in
                # starts a fresh inactivity period instead of immediately looping.
                db().table("auth_activity").upsert({
                    "user_id": user_id,
                    "last_active_at": now.isoformat()
                }, on_conflict="user_id").execute()
                st.session_state.pop(cache_key, None)
                st.logout()
                return

    # First sign-in creates the activity record. Visits refresh it at most once per minute.
    db().table("auth_activity").upsert({
        "user_id": user_id,
        "last_active_at": now.isoformat()
    }, on_conflict="user_id").execute()
    st.session_state[cache_key] = now

def safe_error(label, error):
    st.error(f"{label}: {error}")

def fetch_questions(amount, difficulty="Any", category=0):
    params = {"amount": amount, "type": "multiple"}
    if difficulty != "Any":
        params["difficulty"] = difficulty.lower()
    if category:
        params["category"] = category
    response = requests.get("https://opentdb.com/api.php", params=params, timeout=25)
    response.raise_for_status()
    payload = response.json()
    if payload.get("response_code") != 0:
        return []
    output = []
    for item in payload["results"]:
        correct = html.unescape(item["correct_answer"])
        wrong = [html.unescape(x) for x in item["incorrect_answers"]]
        answers = wrong + [correct]
        random.shuffle(answers)
        output.append({
            "question": html.unescape(item["question"]),
            "kind": "Multiple choice",
            "answers": answers,
            "correct": correct,
            "explanation": "",
            "image_url": "",
            "difficulty": item.get("difficulty", "mixed"),
            "category": html.unescape(item.get("category", "General"))
        })
    return output

def points_for_seconds(seconds):
    for cutoff, points in POINTS:
        if seconds < cutoff:
            return points
    return 20

def ensure_state():
    defaults = {
        "guest_mode": False, "quiz_active": False, "quiz_finished": False,
        "questions": [], "question_index": 0, "score": 0, "correct_count": 0,
        "answered": False, "feedback": "", "start_time": time.time(),
        "timer_seconds": 0, "score_saved": False, "challenge_result_saved": False, "quiz_mode": "normal",
        "quiz_title": "Quiz", "selected_answers": [], "last_result_id": None
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value

def begin_quiz(questions, title, timer=0, mode="normal"):
    if not questions:
        st.warning("There are no questions in this quiz.")
        return
    st.session_state.questions = questions
    st.session_state.quiz_title = title
    st.session_state.timer_seconds = timer
    st.session_state.question_index = 0
    st.session_state.score = 0
    st.session_state.correct_count = 0
    st.session_state.quiz_active = True
    st.session_state.quiz_finished = False
    st.session_state.answered = False
    st.session_state.feedback = ""
    st.session_state.score_saved = False
    st.session_state.quiz_mode = mode
    st.session_state.start_time = time.time()
    st.session_state.selected_answers = []
    st.session_state.challenge_result_saved = False
    st.rerun()

def get_player_profile(user_id, display_name, email):
    result = db().table("players").select("*").eq("user_id", user_id).limit(1).execute()
    if result.data:
        row = result.data[0]
        if row.get("display_name") != display_name:
            db().table("players").update({"display_name": display_name}).eq("user_id", user_id).execute()
        return row
    db().table("players").insert({
        "user_id": user_id, "display_name": display_name,
        "email": email or "", "bio": "", "avatar_url": "",
        "total_points": 0, "best_score": 0, "quizzes_played": 0,
        "correct_answers": 0, "current_streak": 0, "best_streak": 0,
        "last_played": None
    }).execute()
    return db().table("players").select("*").eq("user_id", user_id).single().execute().data

def award_badges(user_id, profile, score):
    quizzes = int(profile.get("quizzes_played", 0))
    correct = int(profile.get("correct_answers", 0))
    unlocked = []
    for key, title, description, threshold in BADGES:
        achieved = (
            (key == "first_quiz" and quizzes >= 1) or
            (key == "five_quizzes" and quizzes >= 5) or
            (key == "ten_quizzes" and quizzes >= 10) or
            (key == "hundred_correct" and correct >= 100) or
            (key == "high_score" and score >= 400)
        )
        if achieved:
            existing = db().table("player_badges").select("id").eq("user_id", user_id).eq("badge_key", key).execute()
            if not existing.data:
                db().table("player_badges").insert({
                    "user_id": user_id, "badge_key": key,
                    "badge_title": title, "description": description
                }).execute()
                unlocked.append(title)
    return unlocked

def save_result(user_id, display_name, email, score, correct, total, title, mode):
    # This write is performed by the Streamlit server, not browser JavaScript.
    # For a high-stakes public competition, move score validation into a trusted backend.
    profile = get_player_profile(user_id, display_name, email)
    today = date.today().isoformat()
    last = profile.get("last_played")
    streak = int(profile.get("current_streak", 0))
    if last == today:
        new_streak = streak
    elif last:
        try:
            gap = (date.today() - date.fromisoformat(last)).days
            new_streak = streak + 1 if gap == 1 else 1
        except Exception:
            new_streak = 1
    else:
        new_streak = 1
    db().table("quiz_history").insert({
        "user_id": user_id, "quiz_title": title, "mode": mode,
        "points": score, "correct_answers": correct, "total_questions": total
    }).execute()
    db().table("players").update({
        "display_name": display_name,
        "total_points": int(profile.get("total_points", 0)) + score,
        "best_score": max(int(profile.get("best_score", 0)), score),
        "quizzes_played": int(profile.get("quizzes_played", 0)) + 1,
        "correct_answers": int(profile.get("correct_answers", 0)) + correct,
        "current_streak": new_streak,
        "best_streak": max(int(profile.get("best_streak", 0)), new_streak),
        "last_played": today
    }).eq("user_id", user_id).execute()
    updated = db().table("players").select("*").eq("user_id", user_id).single().execute().data
    return award_badges(user_id, updated, score)

def leaderboard():
    rows = db().table("players").select(
        "user_id,display_name,avatar_url,total_points,best_score,quizzes_played,correct_answers,current_streak"
    ).execute().data or []
    return rows

def load_custom_questions(category=None):
    query = db().table("custom_questions").select("*").eq("is_active", True)
    if category and category != "All":
        query = query.eq("category", category)
    records = query.execute().data or []
    random.shuffle(records)
    result = []
    for r in records:
        options = r.get("options") or []
        result.append({
            "question": r["question"], "kind": r["question_type"],
            "answers": options, "correct": r["correct_answer"],
            "explanation": r.get("explanation") or "",
            "image_url": r.get("image_url") or "",
            "difficulty": r.get("difficulty") or "mixed",
            "category": r.get("category") or "Custom"
        })
    return result

def is_admin(email):
    configured = st.secrets.get("app", {}).get("admin_email", "")
    return bool(email and configured and email.lower() == configured.lower())

def page_header():
    st.markdown('<div class="hero-title">🏆 Quiz Challenge</div>', unsafe_allow_html=True)
    st.caption("Play. Learn. Compete. Become the champion.")

def render_leaderboard():
    st.subheader("🌍 Global Leaderboard")
    try:
        rows = leaderboard()
        total_tab, average_tab, accuracy_tab = st.tabs(["🥇 Total points", "⭐ Average points", "🎯 Accuracy"])
        with total_tab:
            ranked = sorted(rows, key=lambda x: (x["total_points"], x["best_score"]), reverse=True)
            st.dataframe([{
                "Rank": i, "Player": p["display_name"], "Total points": p["total_points"],
                "Best quiz": p["best_score"], "Quizzes": p["quizzes_played"]
            } for i, p in enumerate(ranked, 1)], use_container_width=True, hide_index=True)
        with average_tab:
            ranked = [p for p in rows if p["quizzes_played"]]
            ranked.sort(key=lambda p: p["total_points"] / p["quizzes_played"], reverse=True)
            st.dataframe([{
                "Rank": i, "Player": p["display_name"],
                "Average points": round(p["total_points"] / p["quizzes_played"], 1),
                "Quizzes": p["quizzes_played"]
            } for i, p in enumerate(ranked, 1)], use_container_width=True, hide_index=True)
        with accuracy_tab:
            ranked = [p for p in rows if p["correct_answers"] or p["quizzes_played"]]
            ranked.sort(key=lambda p: p["correct_answers"], reverse=True)
            st.dataframe([{
                "Rank": i, "Player": p["display_name"],
                "Correct answers": p["correct_answers"], "Quizzes": p["quizzes_played"]
            } for i, p in enumerate(ranked, 1)], use_container_width=True, hide_index=True)
    except Exception as e:
        safe_error("Leaderboard unavailable", e)

def render_profile(user_id, display_name, email):
    st.subheader("👤 My profile")
    try:
        profile = get_player_profile(user_id, display_name, email)
        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Total points", profile.get("total_points", 0))
        c2.metric("Quizzes played", profile.get("quizzes_played", 0))
        c3.metric("Best score", profile.get("best_score", 0))
        c4.metric("Daily streak", profile.get("current_streak", 0))
        with st.form("profile_form"):
            new_name = st.text_input("Display name", value=profile.get("display_name") or display_name, max_chars=40)
            bio = st.text_area("About me", value=profile.get("bio") or "", max_chars=240)
            avatar = st.text_input("Profile picture URL (optional)", value=profile.get("avatar_url") or "")
            save = st.form_submit_button("Save profile")
        if save:
            if not new_name.strip():
                st.warning("Display name cannot be empty.")
            else:
                db().table("players").update({
                    "display_name": new_name.strip(), "bio": bio.strip(), "avatar_url": avatar.strip()
                }).eq("user_id", user_id).execute()
                st.success("Profile updated.")
                st.rerun()
        if profile.get("avatar_url"):
            st.image(profile["avatar_url"], width=130)
        if profile.get("bio"):
            st.write(profile["bio"])
        st.caption(f"Best streak: {profile.get('best_streak', 0)} days · Correct answers: {profile.get('correct_answers', 0)}")
        st.markdown("#### 🏅 My badges")
        badges = db().table("player_badges").select("*").eq("user_id", user_id).order("created_at", desc=True).execute().data or []
        if badges:
            for b in badges:
                st.write(f"🏅 **{b['badge_title']}** — {b.get('description', '')}")
        else:
            st.info("Complete quizzes to unlock badges.")
        st.markdown("#### 📚 Quiz history")
        history = db().table("quiz_history").select("*").eq("user_id", user_id).order("created_at", desc=True).limit(30).execute().data or []
        if history:
            st.dataframe([{
                "Date": x["created_at"][:10], "Quiz": x["quiz_title"], "Mode": x["mode"],
                "Points": x["points"], "Correct": f"{x['correct_answers']}/{x['total_questions']}"
            } for x in history], use_container_width=True, hide_index=True)
        else:
            st.info("Your completed quizzes will appear here.")
    except Exception as e:
        safe_error("Could not load profile", e)

def render_friends(user_id):
    st.subheader("🤝 Friends")
    try:
        players = db().table("players").select("user_id,display_name").neq("user_id", user_id).execute().data or []
        by_id = {p["user_id"]: p["display_name"] for p in players}
        with st.form("friend_request_form"):
            choices = {f"{p['display_name']} ({p['user_id'][:8]}…)": p["user_id"] for p in players}
            selected = st.selectbox("Find a player", list(choices.keys())) if choices else None
            send = st.form_submit_button("Send friend request", disabled=not choices)
        if send and selected:
            target = choices[selected]
            existing = db().table("friendships").select("id").or_(
                f"and(requester_id.eq.{user_id},addressee_id.eq.{target}),and(requester_id.eq.{target},addressee_id.eq.{user_id})"
            ).execute().data
            if existing:
                st.info("A friendship or request already exists.")
            else:
                db().table("friendships").insert({"requester_id": user_id, "addressee_id": target, "status": "pending"}).execute()
                st.success("Friend request sent.")
        incoming = db().table("friendships").select("*").eq("addressee_id", user_id).eq("status", "pending").execute().data or []
        if incoming:
            st.markdown("#### Incoming requests")
            for req in incoming:
                sender = by_id.get(req["requester_id"], "Player")
                a, b = st.columns([3, 1])
                a.write(sender)
                if b.button("Accept", key=f"accept_{req['id']}"):
                    db().table("friendships").update({"status": "accepted"}).eq("id", req["id"]).execute()
                    st.rerun()
        accepted = db().table("friendships").select("*").eq("status", "accepted").or_(
            f"requester_id.eq.{user_id},addressee_id.eq.{user_id}"
        ).execute().data or []
        st.markdown("#### Your friends")
        friend_ids = [x["addressee_id"] if x["requester_id"] == user_id else x["requester_id"] for x in accepted]
        if friend_ids:
            for fid in friend_ids:
                st.write("👤 " + by_id.get(fid, fid[:8]))
        else:
            st.info("No friends yet. Send a request to another player.")
    except Exception as e:
        safe_error("Friends feature unavailable", e)

def render_challenges(user_id):
    st.subheader("⚔️ Head-to-head friend challenges")
    st.caption("Accept a challenge, play the same five questions as your friend, then compare scores.")
    try:
        friendships = db().table("friendships").select("*").eq("status", "accepted").or_(f"requester_id.eq.{user_id},addressee_id.eq.{user_id}").execute().data or []
        friend_ids = [x["addressee_id"] if x["requester_id"] == user_id else x["requester_id"] for x in friendships]
        people = db().table("players").select("user_id,display_name").in_("user_id", friend_ids).execute().data or [] if friend_ids else []
        st.markdown("#### Send a new challenge")
        if people:
            opts = {f"{x['display_name']} · {x['user_id'][:7]}": x["user_id"] for x in people}
            with st.form("challenge_form"):
                who = st.selectbox("Choose a friend", list(opts))
                note = st.text_input("Message", "Think you can beat my score?")
                send = st.form_submit_button("⚔️ Send challenge")
            if send:
                db().table("challenges").insert({"challenger_id":user_id,"opponent_id":opts[who],"message":note.strip(),"status":"pending"}).execute()
                st.success("Challenge sent!")
                st.rerun()
        else:
            st.info("Add a friend first from the Friends page.")

        incoming = db().table("challenges").select("*").eq("opponent_id",user_id).eq("status","pending").order("created_at",desc=True).execute().data or []
        st.markdown("#### Incoming invitations")
        if not incoming: st.caption("No pending invitations.")
        for ch in incoming:
            with st.container(border=True):
                st.write(ch.get("message") or "You have been challenged!")
                if st.button("Accept and prepare match",key=f"accept_{ch['id']}"):
                    with st.spinner("Preparing shared questions..."):
                        qs=fetch_questions(5,"Any",0)
                    if qs:
                        db().table("challenges").update({"status":"active","challenge_questions":qs}).eq("id",ch["id"]).execute()
                        st.success("Match ready. Both players can now play!")
                        st.rerun()
                    else: st.error("Could not load questions. Try again.")

        active=db().table("challenges").select("*").eq("status","active").or_(f"challenger_id.eq.{user_id},opponent_id.eq.{user_id}").order("created_at",desc=True).execute().data or []
        st.markdown("#### Active matches")
        if not active: st.caption("No active matches right now.")
        for ch in active:
            with st.container(border=True):
                other=ch["opponent_id"] if ch["challenger_id"]==user_id else ch["challenger_id"]
                name_rows=db().table("players").select("display_name").eq("user_id",other).limit(1).execute().data or []
                other_name=name_rows[0]["display_name"] if name_rows else "Friend"
                results=db().table("challenge_results").select("*").eq("challenge_id",ch["id"]).execute().data or []
                mine=next((r for r in results if r["user_id"]==user_id),None)
                rival=next((r for r in results if r["user_id"]!=user_id),None)
                st.write(f"**Match #{ch['id']} vs {other_name}**")
                if mine: st.success(f"Your score: {mine['points']} ({mine['correct_answers']}/{mine['total_questions']} correct)")
                else:
                    st.info("You have not played yet.")
                    if st.button("▶️ Play your match",key=f"play_match_{ch['id']}",type="primary"):
                        qs=ch.get("challenge_questions") or []
                        if qs: begin_quiz(qs,f"Head-to-head match #{ch['id']}",20,f"challenge:{ch['id']}")
                        else: st.error("The shared questions are missing. Please create a new challenge.")
                if rival: st.write(f"Friend's score: **{rival['points']}**")
                else: st.caption("Waiting for your friend to finish.")

        done=db().table("challenges").select("*").eq("status","completed").or_(f"challenger_id.eq.{user_id},opponent_id.eq.{user_id}").order("created_at",desc=True).limit(20).execute().data or []
        st.markdown("#### Completed matches")
        for ch in done:
            rs=db().table("challenge_results").select("*").eq("challenge_id",ch["id"]).execute().data or []
            if len(rs)==2:
                a=next((r for r in rs if r["user_id"]==ch["challenger_id"]),None); b=next((r for r in rs if r["user_id"]==ch["opponent_id"]),None)
                names=db().table("players").select("user_id,display_name").in_("user_id",[ch["challenger_id"],ch["opponent_id"]]).execute().data or []
                nm={x["user_id"]:x["display_name"] for x in names}
                if a and b:
                    verdict=(f"🏆 {nm.get(a['user_id'],'Player 1')} won" if a["points"]>b["points"] else f"🏆 {nm.get(b['user_id'],'Player 2')} won" if b["points"]>a["points"] else "🤝 It's a tie!")
                    st.write(f"Match #{ch['id']}: **{verdict}** · {a['points']} : {b['points']}")
    except Exception as e: safe_error("Challenges unavailable",e)

def render_daily_challenge():
    st.subheader("📅 Daily challenge")
    today = date.today().isoformat()
    try:
        row = db().table("daily_challenges").select("*").eq("challenge_date", today).limit(1).execute().data
        if not row:
            with st.spinner("Preparing today's challenge..."):
                questions = fetch_questions(5, "Any", 0)
                if not questions:
                    st.warning("Daily challenge questions could not be loaded. Try again later.")
                    return
                db().table("daily_challenges").insert({
                    "challenge_date": today, "questions": questions, "title": f"Daily Challenge — {today}"
                }).execute()
                row = db().table("daily_challenges").select("*").eq("challenge_date", today).limit(1).execute().data
        questions = row[0]["questions"]
        st.write("Five questions. One daily attempt is recommended. Guest results are not saved.")
        if st.button("Start today's challenge", type="primary"):
            begin_quiz(questions, row[0]["title"], 20, "daily")
    except Exception as e:
        safe_error("Daily challenge unavailable", e)

def render_admin():
    st.subheader("🛠️ Admin panel — custom question manager")
    st.caption("Only the email configured in [app].admin_email can access this page.")
    with st.form("add_question"):
        question = st.text_area("Question")
        qtype = st.selectbox("Question type", ["Multiple choice", "True / False", "Fill in the blank"])
        category = st.text_input("Category", "Custom")
        difficulty = st.selectbox("Difficulty", ["easy", "medium", "hard"])
        image_url = st.text_input("Image URL (optional)")
        explanation = st.text_area("Explanation (optional)")
        options = []
        correct = ""
        if qtype == "Multiple choice":
            c1, c2 = st.columns(2)
            with c1:
                o1 = st.text_input("Option A")
                o2 = st.text_input("Option B")
            with c2:
                o3 = st.text_input("Option C")
                o4 = st.text_input("Option D")
            options = [x.strip() for x in [o1, o2, o3, o4] if x.strip()]
            correct = st.selectbox("Correct answer", options) if options else ""
        elif qtype == "True / False":
            options = ["True", "False"]
            correct = st.selectbox("Correct answer", options)
        else:
            correct = st.text_input("Correct answer")
        add = st.form_submit_button("Add question")
    if add:
        if not question.strip() or not correct.strip() or (qtype == "Multiple choice" and len(options) < 2):
            st.warning("Enter a question, a correct answer, and at least two options for multiple choice.")
        else:
            db().table("custom_questions").insert({
                "question": question.strip(), "question_type": qtype,
                "category": category.strip() or "Custom", "difficulty": difficulty,
                "options": options, "correct_answer": correct.strip(),
                "image_url": image_url.strip(), "explanation": explanation.strip(), "is_active": True
            }).execute()
            st.success("Question added.")
            st.rerun()
    records = db().table("custom_questions").select("*").order("created_at", desc=True).execute().data or []
    st.markdown("#### Existing questions")
    for q in records:
        with st.expander(q["question"][:100]):
            st.write(f"{q['question_type']} · {q['category']} · {q['difficulty']}")
            st.write(f"Answer: {q['correct_answer']}")
            with st.form(f"edit_{q['id']}"):
                eq=st.text_area("Edit question",value=q["question"])
                ea=st.text_input("Edit correct answer",value=q["correct_answer"])
                ee=st.text_area("Edit explanation",value=q.get("explanation") or "")
                ei=st.text_input("Edit image URL",value=q.get("image_url") or "")
                save_edit=st.form_submit_button("Save edits")
            if save_edit:
                db().table("custom_questions").update({"question":eq.strip(),"correct_answer":ea.strip(),"explanation":ee.strip(),"image_url":ei.strip()}).eq("id",q["id"]).execute()
                st.success("Question updated.")
                st.rerun()
            if st.button("Delete question",key=f"delq_{q['id']}"):
                db().table("custom_questions").delete().eq("id",q["id"]).execute()
                st.rerun()

def render_game(user_id, display_name, email):
    @st.fragment(run_every="1s")
    def game_fragment():
        qs = st.session_state.questions
        idx = st.session_state.question_index
        if idx >= len(qs):
            st.session_state.quiz_active = False
            st.session_state.quiz_finished = True
            st.rerun()
            return
        q = qs[idx]
        st.header(st.session_state.quiz_title)
        st.progress((idx + 1) / len(qs), text=f"Question {idx + 1} of {len(qs)}")
        st.metric("Current points", st.session_state.score)
        elapsed = time.time() - st.session_state.start_time
        timer = st.session_state.timer_seconds
        if timer and not st.session_state.answered:
            remaining = max(0, timer - int(elapsed))
            st.subheader(f"⏱️ {remaining} seconds remaining")
            if remaining == 0:
                st.session_state.answered = True
                st.session_state.feedback = "⏰ Time's up! No points earned."
                st.rerun(scope="fragment")
        if q.get("image_url"):
            st.image(q["image_url"], use_container_width=True)
        st.markdown(f"### {q['question']}")
        if not st.session_state.answered:
            if q["kind"] == "Fill in the blank":
                answer = st.text_input("Your answer", key=f"fill_{idx}")
                submitted = st.button("Submit answer", key=f"submit_fill_{idx}")
                choices = [(answer, submitted)] if submitted else []
            else:
                choices = []
                for n, option in enumerate(q.get("answers", [])):
                    if st.button(option, key=f"answer_{idx}_{n}", use_container_width=True):
                        choices = [(option, True)]
                        break
            if choices:
                selected = choices[0][0]
                elapsed = time.time() - st.session_state.start_time
                if timer and elapsed >= timer:
                    st.session_state.feedback = "⏰ Time's up! No points earned."
                elif selected.strip().casefold() == q["correct"].strip().casefold():
                    earned = points_for_seconds(elapsed)
                    st.session_state.score += earned
                    st.session_state.correct_count += 1
                    st.session_state.feedback = f"✅ Correct! +{earned} points."
                else:
                    st.session_state.feedback = f"❌ Not quite. Correct answer: {q['correct']}"
                st.session_state.answered = True
                st.rerun(scope="fragment")
        else:
            if st.session_state.feedback.startswith("✅"):
                st.success(st.session_state.feedback)
            else:
                st.warning(st.session_state.feedback)
            if q.get("explanation"):
                st.info("Explanation: " + q["explanation"])
            if st.button("Next question ➡️", type="primary", use_container_width=True, key=f"next_{idx}"):
                st.session_state.question_index += 1
                st.session_state.answered = False
                st.session_state.feedback = ""
                st.session_state.start_time = time.time()
                st.rerun(scope="fragment")
    game_fragment()

def render_results(user_id, display_name, email):
    st.balloons()
    st.header("🏆 Quiz completed!")
    st.metric("Total points", st.session_state.score)
    st.metric("Correct answers", f"{st.session_state.correct_count}/{len(st.session_state.questions)}")
    st.write(f"Well played, {display_name}!")
    if user_id is None:
        st.info("Guest result: your score is temporary and is not saved.")
    elif not st.session_state.score_saved:
        try:
            unlocked = save_result(
                user_id, display_name, email, st.session_state.score,
                st.session_state.correct_count, len(st.session_state.questions),
                st.session_state.quiz_title, st.session_state.quiz_mode
            )
            st.session_state.score_saved = True
            st.success("Your result and profile statistics have been saved.")
            for badge in unlocked:
                st.toast(f"New badge unlocked: {badge} 🏅")
        except Exception as e:
            safe_error("Could not save your result", e)

    if user_id and st.session_state.quiz_mode.startswith("challenge:") and not st.session_state.challenge_result_saved:
        try:
            challenge_id=int(st.session_state.quiz_mode.split(":",1)[1])
            exists=db().table("challenge_results").select("id").eq("challenge_id",challenge_id).eq("user_id",user_id).limit(1).execute().data or []
            if not exists:
                db().table("challenge_results").insert({"challenge_id":challenge_id,"user_id":user_id,"points":st.session_state.score,"correct_answers":st.session_state.correct_count,"total_questions":len(st.session_state.questions)}).execute()
            st.session_state.challenge_result_saved=True
            results=db().table("challenge_results").select("*").eq("challenge_id",challenge_id).execute().data or []
            if len(results)>=2:
                db().table("challenges").update({"status":"completed"}).eq("id",challenge_id).execute()
                if results[0]["points"]>results[1]["points"]: st.success("🏆 Match complete! The first recorded player won.")
                elif results[1]["points"]>results[0]["points"]: st.success("🏆 Match complete! The second recorded player won.")
                else: st.success("🤝 Match complete! It's a tie.")
            else: st.info("Your match score is saved. The winner will be decided when your friend finishes.")
        except Exception as e: safe_error("Could not save match result",e)

    if st.button("➡️ Next", type="primary"):
        st.session_state.quiz_active = False
        st.session_state.quiz_finished = False
        st.session_state.score_saved = False
        st.session_state.challenge_result_saved = False
        st.session_state.questions = []
        st.session_state.question_index = 0
        st.session_state.score = 0
        st.session_state.correct_count = 0
        st.session_state.answered = False
        st.session_state.feedback = ""
        st.session_state.quiz_mode = "normal"
        st.session_state.quiz_title = "Quiz"
        st.rerun()

# -------------------- MAIN APP --------------------
ensure_state()
page_header()
user_id, player_name, player_email = current_identity()
if user_id is not None:
    enforce_one_day_signin_expiry(user_id)
    # st.logout() reruns the app; this also keeps later code from treating the user as signed in.
    if not is_logged_in():
        user_id, player_name, player_email = current_identity()

# Guest and signed-in access are both allowed. The public leaderboard is always available.
if user_id is None and not st.session_state.guest_mode:
    st.info("You can play as a guest. Sign in with Google to save scores, profiles and progress.")
    c1, c2 = st.columns(2)
    with c1:
        if st.button("👤 Continue as Guest", type="primary", use_container_width=True):
            st.session_state.guest_mode = True
            st.rerun()
    with c2:
        st.button("🔵 Continue with Google", on_click=st.login, use_container_width=True)
elif user_id is not None:
    st.sidebar.success(f"Signed in as {player_name}")
    if st.sidebar.button("Sign out"):
        st.logout()
else:
    st.sidebar.info("Playing as Guest")
    if st.sidebar.button("Exit guest mode"):
        st.session_state.guest_mode = False
        st.rerun()

if user_id is None and st.session_state.guest_mode:
    player_name = "Guest"

# Sidebar navigation
pages = ["Play quiz", "Daily challenge", "Leaderboard"]
if user_id:
    pages += ["My profile", "Friends", "Challenges"]
if is_admin(player_email):
    pages += ["Admin panel"]
page = st.sidebar.radio("Navigation", pages)

# Public leaderboard can be viewed by everyone, including unsigned visitors.
if page == "Leaderboard":
    render_leaderboard()

elif st.session_state.quiz_active:
    render_game(user_id, player_name, player_email)

elif st.session_state.quiz_finished:
    render_results(user_id, player_name, player_email)

elif page == "My profile" and user_id:
    render_profile(user_id, player_name, player_email)

elif page == "Friends" and user_id:
    render_friends(user_id)

elif page == "Challenges" and user_id:
    render_challenges(user_id)

elif page == "Daily challenge":
    render_daily_challenge()

elif page == "Admin panel" and is_admin(player_email):
    try:
        render_admin()
    except Exception as e:
        safe_error("Admin panel error", e)

else:
    st.header("🎮 Create your quiz")
    mode = st.radio("Question source", ["Online trivia", "Custom questions"], horizontal=True)
    if mode == "Online trivia":
        c1, c2, c3 = st.columns(3)
        with c1:
            count = st.selectbox("Number of questions", [5, 10, 15, 20])
        with c2:
            difficulty = st.selectbox("Difficulty", ["Any", "Easy", "Medium", "Hard"])
        with c3:
            category_name = st.selectbox("Category", list(CATEGORIES.keys()))
        timer_choice = st.selectbox("Timer per question", ["No timer", "10 seconds", "15 seconds", "30 seconds", "45 seconds", "60 seconds"])
        st.markdown("**Speed scoring:** Under 5s = 100 · Under 10s = 80 · Under 15s = 60 · Under 20s = 40 · 20s+ = 20 · Incorrect = 0")
        if st.button("🚀 Start quiz", type="primary"):
            try:
                with st.spinner("Loading questions..."):
                    questions = fetch_questions(count, difficulty, CATEGORIES[category_name])
                if not questions:
                    st.warning("No questions were returned. Try another category or question count.")
                else:
                    seconds = 0 if timer_choice == "No timer" else int(timer_choice.split()[0])
                    begin_quiz(questions, f"{category_name} Quiz", seconds, "normal")
            except Exception as e:
                safe_error("Could not load questions", e)
    else:
        try:
            custom = load_custom_questions()
            if not custom:
                st.info("No custom questions have been added by the admin yet.")
            else:
                cats = ["All"] + sorted(set(q["category"] for q in custom))
                selected_cat = st.selectbox("Custom category", cats)
                selected = [q for q in custom if selected_cat == "All" or q["category"] == selected_cat]
                count = st.selectbox("Number of questions", [x for x in [5, 10, 15, 20] if x <= len(selected)] or [len(selected)])
                timer_choice = st.selectbox("Timer per question", ["No timer", "10 seconds", "20 seconds", "30 seconds"])
                if st.button("🚀 Start custom quiz", type="primary"):
                    random.shuffle(selected)
                    seconds = 0 if timer_choice == "No timer" else int(timer_choice.split()[0])
                    begin_quiz(selected[:count], "Community Quiz", seconds, "custom")
        except Exception as e:
            safe_error("Could not load custom questions", e)

# Always show a leaderboard link/summary below the main page for easy discovery.
st.divider()
st.caption("Guest scores are temporary. Sign in with Google to save your profile, quiz history, badges and leaderboard points.")
