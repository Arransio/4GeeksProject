(function () {
  "use strict";

  const SCHEMA_VERSION = "1.0";
  const BATCH_SIZE = 20;
  const FLUSH_INTERVAL_MS = 10_000;
  const MAX_ATTEMPTS = 3;
  const RETRY_BASE_MS = 1_000;
  const SESSION_KEY = "healthcore.telemetry.sessionId";
  const USER_KEY = "healthcore.telemetry.userId";

  let queue = [];
  let flushTimer = null;
  let sending = false;
  let retryTimer = null;

  function getSessionId() {
    let sessionId = sessionStorage.getItem(SESSION_KEY);
    if (!sessionId) {
      sessionId = createUuid();
      sessionStorage.setItem(SESSION_KEY, sessionId);
    }
    return sessionId;
  }

  function getUserId() {
    const configured = sessionStorage.getItem(USER_KEY);
    return configured || "anonymous-operator";
  }

  function createUuid() {
    if (globalThis.crypto && typeof globalThis.crypto.randomUUID === "function") {
      return globalThis.crypto.randomUUID();
    }
    return "evt-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2);
  }

  function getEndpoint() {
    if (typeof window !== "undefined" && window.__HEALTHCORE_ENV__) {
      const configured = window.__HEALTHCORE_ENV__.NEXT_PUBLIC_TELEMETRY_ENDPOINT;
      if (configured) return configured;
    }
    const meta = document.querySelector('meta[name="healthcore-telemetry-endpoint"]');
    if (meta && meta.content) return meta.content;
    throw new Error("NEXT_PUBLIC_TELEMETRY_ENDPOINT is not configured");
  }

  function scheduleFlush() {
    if (flushTimer) return;
    flushTimer = window.setTimeout(function () {
      flushTimer = null;
      flush(false);
    }, FLUSH_INTERVAL_MS);
  }

  function track(eventType, properties) {
    if (typeof eventType !== "string" || !eventType.trim()) return;
    const safeProperties = properties && typeof properties === "object" && !Array.isArray(properties)
      ? properties
      : {};

    queue.push({
      eventId: createUuid(),
      timestamp: new Date().toISOString(),
      sessionId: getSessionId(),
      userId: getUserId(),
      event_type: eventType,
      schemaVersion: SCHEMA_VERSION,
      requestId: createUuid(),
      properties: safeProperties,
    });

    if (queue.length >= BATCH_SIZE) {
      flush(false);
      return;
    }
    scheduleFlush();
  }

  async function postBatch(batch) {
    const response = await fetch(getEndpoint(), {
      method: "POST",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify({ events: batch }),
      keepalive: true,
    });
    if (!response.ok) {
      throw new Error("Telemetry HTTP " + response.status);
    }
  }

  async function sendWithRetry(batch, retryNumber) {
    if (retryNumber > MAX_ATTEMPTS) return;
    const delay = RETRY_BASE_MS * Math.pow(2, retryNumber - 1);
    retryTimer = window.setTimeout(function () {
      retryTimer = null;
      postBatch(batch).catch(function () {
        sendWithRetry(batch, retryNumber + 1);
      });
    }, delay);
  }

  async function flush(_useBeacon) {
    if (sending || queue.length === 0) return;
    sending = true;
    const batch = queue;
    queue = [];

    try {
      await postBatch(batch);
    } catch (_error) {
      sendWithRetry(batch, 1);
    } finally {
      sending = false;
    }
  }

  function flushWithBeacon() {
    if (queue.length === 0) return;
    if (!navigator.sendBeacon) {
      flush(false);
      return;
    }

    const batch = queue;
    queue = [];
    const payload = new Blob([JSON.stringify({ events: batch })], { type: "application/json" });
    const queued = navigator.sendBeacon(getEndpoint(), payload);
    if (!queued) {
      sendWithRetry(batch, 1);
    }
  }

  function rating(metricName, value) {
    if (metricName === "cls") return value <= 0.1 ? "good" : value <= 0.25 ? "needs_improvement" : "poor";
    if (metricName === "lcp" || metricName === "fcp") return value <= 2500 ? "good" : value <= 4000 ? "needs_improvement" : "poor";
    if (metricName === "inp") return value <= 200 ? "good" : value <= 500 ? "needs_improvement" : "poor";
    return value <= 800 ? "good" : value <= 1800 ? "needs_improvement" : "poor";
  }

  function recordWebVital(metricName, value) {
    track("performance_web_vital_recorded", {
      route: getRoute(),
      metric_name: metricName,
      metric_value: Number(value),
      rating: rating(metricName, Number(value)),
    });
  }

  function getRoute() {
    const meta = document.querySelector('meta[name="healthcore-route"]');
    return meta && meta.content ? meta.content : (window.location.pathname || "/");
  }

  function instrumentWebVitals() {
    let clsValue = 0;
    let inpValue = 0;
    let clsRecorded = false;

    if (typeof PerformanceObserver === "undefined") {
      const navigation = performance.getEntriesByType("navigation")[0];
      if (navigation) recordWebVital("ttfb", navigation.responseStart);
      return;
    }

    try {
      const navigation = performance.getEntriesByType("navigation")[0];
      if (navigation) recordWebVital("ttfb", navigation.responseStart);

      const fcpObserver = new PerformanceObserver(function (list) {
        const entry = list.getEntries()[0];
        if (entry) recordWebVital("fcp", entry.startTime);
        fcpObserver.disconnect();
      });
      fcpObserver.observe({ type: "paint", buffered: true });

      const lcpObserver = new PerformanceObserver(function (list) {
        const entries = list.getEntries();
        const entry = entries[entries.length - 1];
        if (entry) recordWebVital("lcp", entry.startTime);
      });
      lcpObserver.observe({ type: "largest-contentful-paint", buffered: true });

      const clsObserver = new PerformanceObserver(function (list) {
        list.getEntries().forEach(function (entry) {
          if (!entry.hadRecentInput) clsValue += entry.value;
        });
      });
      clsObserver.observe({ type: "layout-shift", buffered: true });

      const inpObserver = new PerformanceObserver(function (list) {
        list.getEntries().forEach(function (entry) {
          const duration = entry.duration || 0;
          if (duration > inpValue) inpValue = duration;
        });
      });
      inpObserver.observe({ type: "event", buffered: true, durationThreshold: 16 });

      function recordSessionMetrics() {
        if (!clsRecorded) {
          recordWebVital("cls", clsValue);
          clsRecorded = true;
        }
        if (inpValue > 0) recordWebVital("inp", inpValue);
      }

      document.addEventListener("visibilitychange", function () {
        if (document.visibilityState === "hidden") recordSessionMetrics();
      });
      window.addEventListener("pagehide", recordSessionMetrics);
    } catch (_error) {}
  }

  instrumentWebVitals();

  document.addEventListener("visibilitychange", function () {
    if (document.visibilityState === "hidden") flushWithBeacon();
  });
  window.addEventListener("pagehide", flushWithBeacon);

  window.HealthCoreTelemetry = Object.freeze({ track: track });
})();
