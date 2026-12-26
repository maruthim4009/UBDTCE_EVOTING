import { useCallback, useEffect, useRef, useState } from "react";

export const TEMPORARY_MESSAGE_DURATION_MS = 5000;

function hasMessage(value) {
  if (typeof value === "string") return Boolean(value);
  if (Array.isArray(value)) return value.length > 0;
  return Boolean(value && typeof value === "object" && Object.keys(value).length);
}

function emptyValueFor(initialValue) {
  if (typeof initialValue === "string") return "";
  if (Array.isArray(initialValue)) return [];
  return {};
}

/**
 * State for a transient UI message. Every update replaces the preceding timer,
 * including repeated text, so a new message always receives a full five seconds.
 */
export default function useTemporaryMessageState(initialValue = "") {
  const [value, setValue] = useState(initialValue);
  const latestValue = useRef(initialValue);
  const timerId = useRef(null);
  const emptyValue = useRef(emptyValueFor(initialValue));

  const clearTimer = useCallback(() => {
    if (timerId.current !== null) {
      window.clearTimeout(timerId.current);
      timerId.current = null;
    }
  }, []);

  const setTemporaryMessage = useCallback((nextValue) => {
    const resolvedValue = typeof nextValue === "function"
      ? nextValue(latestValue.current)
      : nextValue;

    latestValue.current = resolvedValue;
    clearTimer();
    setValue(resolvedValue);

    if (!hasMessage(resolvedValue)) return;

    timerId.current = window.setTimeout(() => {
      timerId.current = null;
      latestValue.current = emptyValue.current;
      setValue(emptyValue.current);
    }, TEMPORARY_MESSAGE_DURATION_MS);
  }, [clearTimer]);

  useEffect(() => clearTimer, [clearTimer]);

  return [value, setTemporaryMessage];
}
