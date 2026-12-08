"use client";

// AC8: when the API answers 401, ask for a key (kept in this browser only, sent as X-API-Key) and retry. The same
// dialog, opened from the masthead, shows whether a key is stored and removes it. In local mode nothing asks.
import { useEffect, useRef, useState } from "react";
import { getKey, setKey, setKeyPrompt } from "@/lib/api";

export function KeyDialog() {
  const dialog = useRef<HTMLDialogElement>(null);
  const resolver = useRef<((key: string | null) => void) | null>(null);
  const [reason, setReason] = useState<string | null>(null);
  const [value, setValue] = useState("");
  const [stored, setStored] = useState(false);

  useEffect(() => {
    setKeyPrompt(
      (why) =>
        new Promise<string | null>((resolve) => {
          resolver.current = resolve;
          setReason(why);
          setValue("");
          setStored(Boolean(getKey()));
          dialog.current?.showModal();
        }),
    );
    return () => setKeyPrompt(null);
  }, []);

  const close = (key: string | null) => {
    dialog.current?.close();
    resolver.current?.(key);
    resolver.current = null;
  };

  const open = () => {
    setReason(null);
    setValue("");
    setStored(Boolean(getKey()));
    dialog.current?.showModal();
  };

  return (
    <>
      <button type="button" className="btn ghost small" onClick={open}>
        <span aria-hidden="true">⚿</span> API key
      </button>
      <dialog ref={dialog} aria-labelledby="key-title" onCancel={() => close(null)}>
        <form
          method="dialog"
          className="stack"
          onSubmit={(e) => {
            e.preventDefault();
            const key = value.trim();
            if (!key) return;
            setKey(key);
            close(key);
          }}
        >
          <h2 id="key-title">API key</h2>
          {reason ? (
            <p role="alert">
              The API asks for a key: <b>{reason}</b>
            </p>
          ) : (
            <p className="muted">
              {stored ? "A key is stored in this browser." : "No key is stored: the API is in local mode or will ask."}
            </p>
          )}
          <div>
            <label htmlFor="api-key">Key</label>
            <input
              id="api-key"
              type="password"
              autoComplete="off"
              spellCheck={false}
              value={value}
              onChange={(e) => setValue(e.target.value)}
            />
            <p className="hint">Kept in this browser only and sent as the X-API-Key header.</p>
          </div>
          <div className="spread">
            {stored ? (
              <button
                type="button"
                className="btn danger small"
                onClick={() => {
                  setKey(null);
                  setStored(false);
                }}
              >
                Remove stored key
              </button>
            ) : (
              <span />
            )}
            <div className="row">
              <button type="button" className="btn" onClick={() => close(null)}>
                Cancel
              </button>
              <button type="submit" className="btn primary" disabled={!value.trim()}>
                Save key
              </button>
            </div>
          </div>
        </form>
      </dialog>
    </>
  );
}
