// Status as icon + text + colour: readable without colour and by a screen reader (the icon is decoration).
import type { MatchStatus, RunStatus } from "@/lib/types";
import type { StepState } from "@/lib/run";

type Tone = "ok" | "warn" | "bad" | "info" | "mute";
const RUN: Record<RunStatus, [string, string, Tone]> = {
  running: ["◷", "Running", "info"],
  awaiting_triage: ["◆", "Your decision", "warn"],
  awaiting_approval: ["◆", "Your approval", "warn"],
  done: ["✓", "Done", "ok"],
  rejected: ["✕", "Rejected", "mute"],
  stopped: ["–", "Skipped", "mute"],
  error: ["!", "Error", "bad"],
};
const MATCH: Record<MatchStatus, [string, string, Tone]> = {
  direct: ["✓", "Direct", "ok"],
  transferable: ["↻", "Transferable", "warn"],
  missing: ["✕", "Missing", "bad"],
};
export const STEP: Record<StepState, [string, string, Tone]> = {
  pending: ["○", "Not yet", "mute"],
  running: ["◷", "Running", "info"],
  done: ["✓", "Done", "ok"],
  error: ["!", "Failed", "bad"],
  waiting: ["◆", "Waiting for you", "warn"],
};

function Badge({ icon, text, tone }: { icon: string; text: string; tone: Tone }) {
  return (
    <span className={`badge tone-${tone}`}>
      <span className="ico" aria-hidden="true">
        {icon}
      </span>
      {text}
    </span>
  );
}

export function RunBadge({ status }: { status: RunStatus }) {
  const [icon, text, tone] = RUN[status] ?? ["?", status, "mute"];
  return <Badge icon={icon} text={text} tone={tone} />;
}

export function MatchBadge({ status }: { status: MatchStatus }) {
  const [icon, text, tone] = MATCH[status];
  return <Badge icon={icon} text={text} tone={tone} />;
}

export function ApplicationBadge({ status }: { status: string }) {
  const tone: Tone = status === "offer" ? "ok" : status === "rejected" ? "mute" : status === "draft" ? "info" : "warn";
  return <Badge icon="●" text={status} tone={tone} />;
}
