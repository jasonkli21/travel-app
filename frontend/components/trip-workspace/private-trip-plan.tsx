"use client";

import { useEffect, useRef, useState } from "react";
import { ApiError, travelApi, type PrivateTripPlanState } from "../../lib/api";
import styles from "./travel-assistant.module.css";

const OUTCOME: Partial<Record<PrivateTripPlanState["state"], string>> = {
  not_sent: "The preview could not be recovered. No confirmation was sent.",
  expired: "The preview expired. Continue planning manually.",
  unknown: "Travel could not verify the outcome. Check the original request status.",
  claimed: "The original request is pending. Check its status.",
  send_started: "Delivery may have started. Check the original request status.",
  quarantined: "Travel withheld the result because the delivery records did not agree.",
};

export function PrivateTripPlan({ tripId }: { tripId: string }) {
  const [state, setState] = useState<PrivateTripPlanState | null>(null);
  const [draft, setDraft] = useState("");
  // This is set only by the successful response to the preview request that
  // submitted the same immutable question. Status recovery cannot recreate it.
  const [previewQuestion, setPreviewQuestion] = useState<string | null>(null);
  const [busy, setBusy] = useState(true);
  const [notice, setNotice] = useState<string | null>(null);
  const active = useRef<AbortController | null>(null);

  useEffect(() => {
    const request = new AbortController();
    active.current = request;
    void travelApi.privatePlanStatus(tripId, request.signal).then((value) => {
      if (!request.signal.aborted) setState(value);
    }).catch(() => {
      if (!request.signal.aborted) setNotice("Private planning is unavailable for this trip.");
    }).finally(() => {
      if (!request.signal.aborted) {
        active.current = null;
        setBusy(false);
      }
    });
    return () => {
      active.current?.abort();
      active.current = null;
    };
  }, [tripId]);

  useEffect(() => {
    const revalidate = () => {
      if (document.visibilityState !== "visible") return;
      active.current?.abort();
      active.current = null;
      setState(null);
      setPreviewQuestion(null);
      setBusy(true);
      const request = new AbortController();
      active.current = request;
      void travelApi.privatePlanStatus(tripId, request.signal).then((value) => {
        if (!request.signal.aborted) setState(value);
      }).catch(() => {
        if (!request.signal.aborted) setNotice("Private planning is unavailable for this trip.");
      }).finally(() => {
        if (!request.signal.aborted) {
          active.current = null;
          setBusy(false);
        }
      });
    };
    window.addEventListener("focus", revalidate);
    document.addEventListener("visibilitychange", revalidate);
    return () => {
      window.removeEventListener("focus", revalidate);
      document.removeEventListener("visibilitychange", revalidate);
    };
  }, [tripId]);

  async function act(operation: "preview" | "confirm" | "status", value?: string) {
    if (active.current) return;
    const request = new AbortController();
    active.current = request;
    setBusy(true);
    setNotice(null);
    setState(null);
    if (operation !== "confirm") setPreviewQuestion(null);
    try {
      const next = operation === "preview" && value
        ? await travelApi.previewPrivatePlan(tripId, value, request.signal)
        : operation === "confirm" && value
          ? await travelApi.confirmPrivatePlan(tripId, value, request.signal)
          : await travelApi.privatePlanStatus(tripId, request.signal);
      if (!request.signal.aborted) {
        setState(next);
        if (operation === "preview" && value && next.state === "preview") {
          setPreviewQuestion(value);
        } else if (operation !== "preview") {
          setPreviewQuestion(null);
        }
        if (operation === "confirm") setDraft("");
      }
    } catch (failure) {
      if (!request.signal.aborted) {
        if (failure instanceof ApiError && failure.status === 410) {
          setState({
            state: "expired", route: "synthetic", intent: null, expires_at: null,
            input_tokens_estimated: null, context: [], answer: null,
          });
          setPreviewQuestion(null);
          setNotice("The preview expired before it could be confirmed. Continue planning manually.");
        } else {
          setNotice(failure instanceof ApiError && failure.status === 404
            ? "The private plan is unavailable for this trip."
            : "The action could not be verified. Check the original request status.");
        }
      }
    } finally {
      if (!request.signal.aborted) {
        active.current = null;
        setBusy(false);
      }
    }
  }

  return (
    <section className={styles.context} aria-labelledby="private-trip-plan-title">
      <h3 id="private-trip-plan-title">Private planning demo</h3>
      <p className="muted">Synthetic test route. Answers arrive as one verified result. You can close this panel and edit the trip manually.</p>
      {busy ? <p role="status">Checking private plan…</p> : null}
      {notice ? <p role="status">{notice}</p> : null}
      {state?.state === "ready" ? (
        <form className={styles.composer} onSubmit={(event) => {
          event.preventDefault();
          if (draft.trim()) void act("preview", draft.trim());
        }}>
          <label htmlFor="private-plan-question">Planning question</label>
          <textarea id="private-plan-question" rows={3} maxLength={1000} value={draft}
            onChange={(event) => setDraft(event.target.value)} />
          <button type="submit" className="secondary" disabled={!draft.trim() || busy}>Preview private context</button>
        </form>
      ) : null}
      {state?.state === "preview" && state.intent ? (
        <div className={styles.preview}>
          <h4>Verified context selected for this request</h4>
          {previewQuestion ? <p>{previewQuestion}</p> : null}
          <ul>{state.context.map((item) => <li key={item}>{item}</li>)}</ul>
          <p>Only the listed fields and history are included. Other trip details are excluded by the synthetic planning contract.</p>
          <p>{state.input_tokens_estimated} estimated input tokens. Expires at {state.expires_at ? new Date(state.expires_at).toLocaleTimeString() : "an unknown time"}.</p>
          {previewQuestion && previewQuestion === draft.trim() ? (
            <button type="button" className="primary" disabled={busy}
              onClick={() => { if (state.intent) void act("confirm", state.intent); }}>
              Confirm synthetic send
            </button>
          ) : <p>The exact original question is not verified on this screen. Continue planning manually.</p>}
        </div>
      ) : null}
      {state?.state === "completed" && state.answer ? (
        <article className={styles.assistantMessage}>
          <h4>Verified synthetic answer</h4>
          <p className={styles.messageText}>{state.answer}</p>
        </article>
      ) : null}
      {state && OUTCOME[state.state] ? <p role="status">{OUTCOME[state.state]}</p> : null}
      {!busy && (notice || state && ["unknown", "claimed", "send_started", "not_sent"].includes(state.state))
        ? <button type="button" className="secondary" onClick={() => void act("status")}>Check original status</button>
        : null}
    </section>
  );
}
