# SwasthyaVoice — Clinic Reception & Follow-Up Co-Pilot

Real-time vernacular and code-switched (Hinglish, Tenglish, Tanglish, Hindi, Telugu, English) hospital and clinic reception voice co-pilot powered by **Gemini Live API** (`gemini-3.8-live`) on **Google Cloud Run**.

## Live Prototype
- **Cloud Run App:** https://swasthyavoice-1052609566563.us-central1.run.app

## Key Capabilities
- **Noisy Waiting-Room Resilience:** Web Audio API Echo Cancellation (AEC), Noise Suppression, and simulated ambient noise toggle.
- **Mid-Sentence Barge-In Handling:** Instant audio queue flush and turn switching when callers change doctors or time slots mid-sentence.
- **Mandatory Two-Step Spoken Read-Back:** Places a temporary slot hold (`hold_appointment_slot`), reads back patient, doctor, slot, and fasting/prep instructions, and finalizes (`confirm_booking`) only after explicit confirmation.
- **Strict Clinical Escalation Boundary:** Zero medical advice—immediately triggers `escalate_to_clinical_staff` on red-flag emergency symptoms.
- **Live Front-Desk Dashboard & Clinic ROI:** Real-time latency telemetry, tool execution trace, slot inventory, and clinic unit-economics tracker.
