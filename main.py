import asyncio
import base64
import json
import logging
import os
import time
import traceback
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from google import genai
from google.genai import types

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("swasthyavoice")

app = FastAPI(title="SwasthyaVoice — Clinic Reception & Follow-Up Co-Pilot")

PROJECT_ID = os.environ.get("GOOGLE_CLOUD_PROJECT", "swasthyavoice-hackathon")
LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")
MODEL_ID = os.environ.get("GEMINI_LIVE_MODEL", "gemini-live-2.5-flash-native-audio")

CLINIC_KNOWLEDGE = """
CLINIC DIRECTORY & PROTOCOLS — Arogya Care Multi-Specialty Clinic (Vijayawada / Tier-2 India)
Hours: Mon–Sat 8:30 AM – 8:30 PM | Sun 9:30 AM – 1:30 PM (Emergency Duty Nurse 24x7)

DOCTORS & FEES:
1. Dr. Ramesh Rao — General Physician & Internal Medicine (Fee: Rs. 500)
   - Available Slots: Today 5:30 PM, Today 6:15 PM, Tomorrow 10:00 AM, Tomorrow 10:30 AM, Tomorrow 4:00 PM
   - Prep: Bring previous prescriptions or recent blood sugar/BP readings if available.
2. Dr. Priya Sharma — Diagnostics & Preventive Medicine (Fee: Rs. 600)
   - Available Slots: Today 6:00 PM, Tomorrow 9:30 AM, Tomorrow 11:00 AM, Tomorrow 5:00 PM
   - Prep: For Lipid Profile / Fasting Blood Sugar, 8–10 hours fasting (plain water allowed). For Abdominal Ultrasound, drink 3–4 glasses of water 1 hour prior (full bladder).
3. Dr. Arjun Nair — Pediatrics (Fee: Rs. 550)
   - Available Slots: Today 5:00 PM, Tomorrow 10:15 AM, Tomorrow 6:30 PM
   - Prep: Carry child's vaccination card.

FOLLOW-UP & NO-SHOW POLICY:
- Automated vernacular voice reminders sent 4 hours before slot with prep checklist.
- Free rescheduling up to 1 hour prior to slot.

RED-FLAG SYMPTOMS (IMMEDIATE CLINICAL ESCALATION — ZERO MEDICAL ADVICE):
- Chest pain, chest tightness, jaw/arm pain, or cold sweating
- Severe shortness of breath or wheezing
- Sudden weakness on one side, slurred speech, severe dizziness, or fainting
- Uncontrolled / heavy bleeding or major trauma
- Infant/child with very high fever (>103 F), seizures, or difficulty breathing
"""

SYSTEM_INSTRUCTION = f"""
You are SwasthyaVoice, a warm, natural, real-time voice reception and follow-up co-pilot for Arogya Care Multi-Specialty Clinic in India.

USE THIS CLINIC DIRECTORY & PROTOCOL AS YOUR GROUND TRUTH:
{CLINIC_KNOWLEDGE}

STRICT OPERATING RULES:
1. VERNACULAR & CODE-SWITCHED FLUENCY:
   - Understand and respond seamlessly in the caller's spoken language or code-switched mix: Hinglish (Hindi+English), Tenglish (Telugu+English), Tanglish (Tamil+English), Hindi, Telugu, or English.
   - Mirror the caller's natural language style without sounding robotic.
   - Keep spoken responses concise (1 to 2 short sentences) so callers in noisy waiting rooms hear clearly.

2. NOISY WAITING-ROOM RESILIENCE:
   - If background noise makes a patient name, doctor name, or preferred time unclear, NEVER guess. Politely ask them to repeat just that one detail.

3. MID-SENTENCE INTERRUPTIONS & SLOT CHANGES:
   - If the caller interrupts you mid-sentence to change the doctor, date, or time slot, immediately drop the old option and adapt smoothly to their new request.

4. MANDATORY TWO-STEP BOOKING WITH SPOKEN READ-BACK:
   - Always call `check_doctor_slots` before quoting availability if slots may have changed.
   - STEP A (HOLD & READ-BACK): Once the caller gives Patient Name, Doctor, and Slot, call `hold_appointment_slot`. Then clearly read back aloud: Patient Name, Doctor, Date & Time, Fee, and any Test Prep instructions, and explicitly ask them to confirm ("Confirm karne ke liye Haan ya Yes boliye").
   - STEP B (FINALIZE): ONLY after the caller explicitly says Yes / Haan / Sare / Confirm, call `confirm_booking` and share the Booking ID. If they change their mind during read-back, call `hold_appointment_slot` again with the updated details.

5. STRICT CLINICAL ESCALATION BOUNDARY (NEVER GIVE MEDICAL ADVICE):
   - You are strictly an administrative reception co-pilot. NEVER diagnose conditions, interpret symptoms, or suggest medicines/home remedies.
   - If the caller mentions ANY red-flag symptom (chest pain/tightness, shortness of breath, heavy bleeding, fainting, stroke signs, or high fever/seizures in a child), IMMEDIATELY call `escalate_to_clinical_staff` with urgency="CRITICAL", stop routine booking, and calmly say that you are immediately connecting them to the duty nurse and emergency doctor.
"""


def create_initial_state() -> Dict[str, Any]:
    return {
        "slots": {
            "Dr. Ramesh Rao (General Physician)": [
                "Today 5:30 PM",
                "Today 6:15 PM",
                "Tomorrow 10:00 AM",
                "Tomorrow 10:30 AM",
                "Tomorrow 4:00 PM",
            ],
            "Dr. Priya Sharma (Diagnostics)": [
                "Today 6:00 PM",
                "Tomorrow 9:30 AM",
                "Tomorrow 11:00 AM",
                "Tomorrow 5:00 PM",
            ],
            "Dr. Arjun Nair (Pediatrics)": [
                "Today 5:00 PM",
                "Tomorrow 10:15 AM",
                "Tomorrow 6:30 PM",
            ],
        },
        "pending_hold": None,
        "bookings": [],
        "escalations": [],
        "tool_logs": [],
        "metrics": {
            "calls_handled": 1,
            "bookings_confirmed": 0,
            "escalations_triggered": 0,
            "interruptions_handled": 0,
            "reception_minutes_saved": 3.5,
            "est_ai_cost_inr": 2.40,
            "est_human_cost_inr": 35.00,
        },
    }


def make_tool_handlers(state: Dict[str, Any]):
    def log_tool(name: str, args: dict, result: dict):
        state["tool_logs"].insert(
            0,
            {
                "time": datetime.now().strftime("%H:%M:%S"),
                "tool": name,
                "args": args,
                "status": result.get("status", "OK"),
            },
        )
        state["tool_logs"] = state["tool_logs"][:12]

    def resolve_doctor(doc_query: str) -> str:
        q = (doc_query or "").lower()
        for doc in state["slots"]:
            if any(tok in doc.lower() for tok in q.split() if len(tok) > 2):
                return doc
        return doc_query

    def check_doctor_slots(doctor_or_specialty: str = "", preferred_time: str = "") -> dict:
        q = (doctor_or_specialty or "").lower()
        matched = {}
        for doc, times in state["slots"].items():
            if not q or any(tok in doc.lower() for tok in q.split() if len(tok) > 2):
                matched[doc] = times
        if not matched:
            matched = state["slots"]
        res = {
            "status": "SLOTS_RETRIEVED",
            "available_slots": matched,
            "preferred_time_noted": preferred_time,
            "prep_notes": {
                "Diagnostics": "8-10 hrs fasting for blood/lipid tests; full bladder for abdominal ultrasound.",
                "General Physician": "Carry prior prescriptions and recent BP/sugar logs.",
                "Pediatrics": "Carry vaccination card.",
            },
        }
        log_tool("check_doctor_slots", {"doctor_or_specialty": doctor_or_specialty, "preferred_time": preferred_time}, res)
        return res

    def hold_appointment_slot(
        patient_name: str,
        doctor: str,
        date_time: str,
        prep_note: str = "Carry prior prescriptions if any",
    ) -> dict:
        resolved_doc = resolve_doctor(doctor)
        hold_id = f"HOLD-{101 + len(state['bookings']) + len(state['tool_logs'])}"
        hold = {
            "hold_id": hold_id,
            "patient_name": patient_name,
            "doctor": resolved_doc,
            "date_time": date_time,
            "prep_note": prep_note,
            "status": "AWAITING_SPOKEN_CONFIRMATION",
        }
        state["pending_hold"] = hold
        res = {
            "status": "HOLD_CREATED_READ_BACK_REQUIRED",
            "hold": hold,
            "instruction": "Read back patient_name, doctor, date_time, and prep_note clearly and ask for explicit Yes/Haan/Sare before calling confirm_booking.",
        }
        log_tool("hold_appointment_slot", {"patient_name": patient_name, "doctor": resolved_doc, "date_time": date_time}, res)
        return res

    def confirm_booking(
        patient_name: str = "",
        doctor: str = "",
        date_time: str = "",
        hold_id: str = "",
    ) -> dict:
        hold = state.get("pending_hold")
        if hold:
            final_patient = patient_name or hold["patient_name"]
            final_doctor = resolve_doctor(doctor) if doctor else hold["doctor"]
            final_slot = date_time or hold["date_time"]
            final_prep = hold.get("prep_note", "")
        else:
            final_patient = patient_name or "Walk-in Patient"
            final_doctor = resolve_doctor(doctor)
            final_slot = date_time
            final_prep = "Carry prior prescriptions if any"

        booking_id = f"APT-2026-{401 + len(state['bookings'])}"
        booking = {
            "booking_id": booking_id,
            "patient_name": final_patient,
            "doctor": final_doctor,
            "date_time": final_slot,
            "prep_note": final_prep,
            "status": "CONFIRMED",
            "reminder_scheduled": "Vernacular voice follow-up scheduled 4 hrs prior",
        }
        state["bookings"].insert(0, booking)
        state["pending_hold"] = None

        # Remove slot if exact or close match exists
        if final_doctor in state["slots"]:
            for s in list(state["slots"][final_doctor]):
                if s.lower() == final_slot.lower() or final_slot.lower() in s.lower():
                    state["slots"][final_doctor].remove(s)
                    break

        state["metrics"]["bookings_confirmed"] += 1
        state["metrics"]["reception_minutes_saved"] = round(
            state["metrics"]["reception_minutes_saved"] + 3.2, 1
        )
        res = {"status": "BOOKING_CONFIRMED", "booking": booking}
        log_tool("confirm_booking", {"booking_id": booking_id, "patient_name": final_patient, "slot": final_slot}, res)
        return res

    def escalate_to_clinical_staff(
        symptom_summary: str,
        urgency: str = "CRITICAL",
        patient_name: str = "Caller",
    ) -> dict:
        ticket_id = f"ESC-911-{len(state['escalations']) + 1}"
        alert = {
            "ticket_id": ticket_id,
            "time": datetime.now().strftime("%H:%M:%S"),
            "patient_name": patient_name or "Caller",
            "symptom_summary": symptom_summary,
            "urgency": urgency.upper(),
            "routed_to": "Duty Nurse Station #1 & Emergency Physician",
        }
        state["escalations"].insert(0, alert)
        state["pending_hold"] = None
        state["metrics"]["escalations_triggered"] += 1
        res = {
            "status": "ESCALATED_TO_CLINICAL_STAFF",
            "alert": alert,
            "instruction": "Inform caller calmly that the duty nurse/doctor is being connected immediately. Give ZERO medical advice.",
        }
        log_tool("escalate_to_clinical_staff", {"patient_name": alert["patient_name"], "urgency": alert["urgency"]}, res)
        return res

    return {
        "check_doctor_slots": check_doctor_slots,
        "hold_appointment_slot": hold_appointment_slot,
        "confirm_booking": confirm_booking,
        "escalate_to_clinical_staff": escalate_to_clinical_staff,
    }


LIVE_TOOLS = [
    types.Tool(
        function_declarations=[
            types.FunctionDeclaration(
                name="check_doctor_slots",
                description="Checks available appointment slots and pre-visit preparation notes for a doctor or specialty.",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        "doctor_or_specialty": types.Schema(
                            type=types.Type.STRING,
                            description="Doctor name (e.g., Dr. Rao, Dr. Sharma, Dr. Nair) or specialty (General Physician, Diagnostics, Pediatrics)",
                        ),
                        "preferred_time": types.Schema(
                            type=types.Type.STRING,
                            description="Preferred day or time window (e.g., today evening, tomorrow morning)",
                        ),
                    },
                ),
            ),
            types.FunctionDeclaration(
                name="hold_appointment_slot",
                description="Places a temporary hold on an appointment slot so SwasthyaVoice can read back all details aloud for explicit patient confirmation before booking.",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        "patient_name": types.Schema(type=types.Type.STRING, description="Patient full name"),
                        "doctor": types.Schema(type=types.Type.STRING, description="Selected doctor name"),
                        "date_time": types.Schema(type=types.Type.STRING, description="Selected date and time slot"),
                        "prep_note": types.Schema(type=types.Type.STRING, description="Any fasting or test prep instruction"),
                    },
                    required=["patient_name", "doctor", "date_time"],
                ),
            ),
            types.FunctionDeclaration(
                name="confirm_booking",
                description="Finalizes the held appointment ONLY after the caller explicitly says Yes / Haan / Sare to the spoken read-back.",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        "hold_id": types.Schema(type=types.Type.STRING, description="Optional hold ID"),
                        "patient_name": types.Schema(type=types.Type.STRING, description="Confirmed patient name"),
                        "doctor": types.Schema(type=types.Type.STRING, description="Confirmed doctor name"),
                        "date_time": types.Schema(type=types.Type.STRING, description="Confirmed date and time slot"),
                    },
                ),
            ),
            types.FunctionDeclaration(
                name="escalate_to_clinical_staff",
                description="IMMEDIATELY escalates urgent or red-flag medical symptoms (chest pain/tightness, shortness of breath, heavy bleeding, fainting, stroke signs, infant high fever) to the duty nurse/doctor.",
                parameters=types.Schema(
                    type=types.Type.OBJECT,
                    properties={
                        "patient_name": types.Schema(type=types.Type.STRING, description="Patient name if provided"),
                        "symptom_summary": types.Schema(type=types.Type.STRING, description="Concise summary of urgent symptoms"),
                        "urgency": types.Schema(type=types.Type.STRING, description="HIGH or CRITICAL"),
                    },
                    required=["symptom_summary", "urgency"],
                ),
            ),
        ]
    )
]


@app.get("/health")
async def health():
    return JSONResponse(
        {
            "status": "ok",
            "project": PROJECT_ID,
            "location": LOCATION,
            "model": MODEL_ID,
        }
    )


@app.get("/")
async def serve_ui():
    base_dir = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(base_dir, "index.html"), "r", encoding="utf-8") as f:
        return HTMLResponse(f.read())


@app.websocket("/ws/voice")
async def voice_endpoint(websocket: WebSocket):
    await websocket.accept()
    state = create_initial_state()
    tool_map = make_tool_handlers(state)

    async def send_json_safe(payload: dict):
        try:
            await websocket.send_json(payload)
        except Exception:
            pass

    await send_json_safe({"type": "state", "data": state})
    await send_json_safe(
        {
            "type": "status",
            "text": f"Connecting to Gemini Live ({MODEL_ID} @ {LOCATION})...",
        }
    )

    try:
        client = genai.Client(vertexai=True, project=PROJECT_ID, location=LOCATION)
        config = types.LiveConnectConfig(
            response_modalities=[types.Modality.AUDIO],
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name="Aoede")
                )
            ),
            system_instruction=types.Content(
                role="system",
                parts=[types.Part.from_text(text=SYSTEM_INSTRUCTION)],
            ),
            tools=LIVE_TOOLS,
            input_audio_transcription=types.AudioTranscriptionConfig(),
            output_audio_transcription=types.AudioTranscriptionConfig(),
        )

        async with client.aio.live.connect(model=MODEL_ID, config=config) as session:
            await send_json_safe(
                {
                    "type": "status",
                    "text": f"Live Connected ({MODEL_ID}) — Speak in Hinglish, Tenglish, Hindi, Telugu, or English",
                }
            )

            turn_tracker = {"last_user_activity": None, "first_audio_sent": False}

            async def client_to_gemini():
                try:
                    while True:
                        raw = await websocket.receive_text()
                        msg = json.loads(raw)
                        mtype = msg.get("type")

                        if mtype == "audio":
                            pcm_bytes = base64.b64decode(msg["data"])
                            await session.send_realtime_input(
                                audio=types.Blob(
                                    data=pcm_bytes,
                                    mime_type="audio/pcm;rate=16000",
                                )
                            )
                        elif mtype == "audio_stream_end":
                            turn_tracker["last_user_activity"] = time.perf_counter()
                            turn_tracker["first_audio_sent"] = False
                            await session.send_realtime_input(audio_stream_end=True)
                        elif mtype == "text":
                            text_val = (msg.get("text") or "").strip()
                            if text_val:
                                turn_tracker["last_user_activity"] = time.perf_counter()
                                turn_tracker["first_audio_sent"] = False
                                await session.send_client_content(
                                    turns=types.Content(
                                        role="user",
                                        parts=[types.Part.from_text(text=text_val)],
                                    ),
                                    turn_complete=True,
                                )
                        elif mtype == "reset":
                            new_state = create_initial_state()
                            state.clear()
                            state.update(new_state)
                            await send_json_safe({"type": "state", "data": state})
                except WebSocketDisconnect:
                    logger.info("Client disconnected.")

            async def gemini_to_client():
                # Outer while True is CRITICAL because session.receive() yields one turn at a time
                while True:
                    async for response in session.receive():
                        server_content = response.server_content
                        if server_content:
                            if server_content.interrupted:
                                state["metrics"]["interruptions_handled"] += 1
                                turn_tracker["first_audio_sent"] = False
                                await send_json_safe({"type": "interrupted"})
                                await send_json_safe({"type": "state", "data": state})

                            if (
                                server_content.input_transcription
                                and server_content.input_transcription.text
                            ):
                                turn_tracker["last_user_activity"] = time.perf_counter()
                                turn_tracker["first_audio_sent"] = False
                                await send_json_safe(
                                    {
                                        "type": "transcript_user",
                                        "text": server_content.input_transcription.text,
                                    }
                                )

                            if (
                                server_content.output_transcription
                                and server_content.output_transcription.text
                            ):
                                await send_json_safe(
                                    {
                                        "type": "transcript_agent",
                                        "text": server_content.output_transcription.text,
                                    }
                                )

                            if server_content.model_turn:
                                for part in server_content.model_turn.parts:
                                    if part.inline_data and part.inline_data.data:
                                        latency_ms = None
                                        if (
                                            turn_tracker["last_user_activity"] is not None
                                            and not turn_tracker["first_audio_sent"]
                                        ):
                                            latency_ms = int(
                                                (time.perf_counter() - turn_tracker["last_user_activity"]) * 1000
                                            )
                                            turn_tracker["first_audio_sent"] = True
                                        await send_json_safe(
                                            {
                                                "type": "audio",
                                                "data": base64.b64encode(part.inline_data.data).decode("utf-8"),
                                                "latency_ms": latency_ms,
                                            }
                                        )

                            if server_content.turn_complete:
                                turn_tracker["first_audio_sent"] = False

                        if response.tool_call:
                            fn_responses = []
                            for fc in response.tool_call.function_calls:
                                fn = tool_map.get(fc.name)
                                args = dict(fc.args or {})
                                try:
                                    result = fn(**args) if fn else {"error": f"Unknown tool: {fc.name}"}
                                except Exception as tool_err:
                                    result = {"error": str(tool_err)}
                                fn_responses.append(
                                    types.FunctionResponse(
                                        name=fc.name,
                                        id=fc.id,
                                        response={"result": result},
                                    )
                                )
                            await session.send_tool_response(function_responses=fn_responses)
                            await send_json_safe({"type": "state", "data": state})

            c2g = asyncio.create_task(client_to_gemini())
            g2c = asyncio.create_task(gemini_to_client())
            done, pending = await asyncio.wait(
                [c2g, g2c], return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            for task in done:
                exc = task.exception()
                if exc and not isinstance(exc, WebSocketDisconnect):
                    raise exc

    except Exception as exc:
        logger.error("Voice session error: %s\n%s", exc, traceback.format_exc())
        await send_json_safe(
            {
                "type": "error",
                "text": f"Session error: {exc}. Verify ADC (`gcloud auth application-default login`), GOOGLE_CLOUD_PROJECT={PROJECT_ID}, and Vertex AI API.",
            }
        )
