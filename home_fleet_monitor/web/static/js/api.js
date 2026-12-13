/* Home Fleet Monitor — JSON transport helpers.
 * Same-origin only; every request is bounded by an AbortController timeout.
 */

export class ApiError extends Error {
  constructor(message, status) {
    super(message);
    this.name = "ApiError";
    this.status = status || 0;
  }
}

async function request(path, options = {}) {
  const { method = "GET", body = null, timeout = 8000, signal = null } = options;
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  if (signal) {
    if (signal.aborted) controller.abort();
    else signal.addEventListener("abort", () => controller.abort(), { once: true });
  }
  const init = {
    method,
    signal: controller.signal,
    headers: { Accept: "application/json" },
    cache: "no-store",
  };
  if (body !== null) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  try {
    const response = await fetch(path, init);
    const contentType = response.headers.get("content-type") || "";
    let payload = null;
    if (contentType.includes("application/json")) {
      payload = await response.json().catch(() => null);
    } else {
      payload = await response.text().catch(() => "");
    }
    if (!response.ok) {
      const message =
        (payload && payload.message) || payload || `HTTP ${response.status}`;
      throw new ApiError(String(message), response.status);
    }
    return payload;
  } catch (err) {
    if (err && err.name === "AbortError") {
      throw new ApiError("request timed out", 0);
    }
    if (err instanceof ApiError) throw err;
    throw new ApiError(err && err.message ? err.message : "network error", 0);
  } finally {
    clearTimeout(timer);
  }
}

export function apiGet(path, options = {}) {
  return request(path, { ...options, method: "GET" });
}

export function apiPost(path, body, options = {}) {
  return request(path, { ...options, method: "POST", body: body || {} });
}

export function apiPut(path, body, options = {}) {
  return request(path, { ...options, method: "PUT", body: body || {} });
}

export function apiDelete(path, options = {}) {
  return request(path, { ...options, method: "DELETE" });
}

/** Single-flight poller with exponential backoff after failures. */
export function createPoller(task, intervalMs) {
  let timer = null;
  let stopped = true;
  let inFlight = false;
  let failures = 0;

  async function tick() {
    if (stopped || inFlight) return;
    inFlight = true;
    try {
      await task();
      failures = 0;
    } catch (err) {
      failures = Math.min(failures + 1, 6);
    } finally {
      inFlight = false;
      if (!stopped) {
        const backoff = failures ? Math.min(intervalMs * 2 ** failures, 30000) : intervalMs;
        timer = setTimeout(tick, backoff);
      }
    }
  }

  return {
    start() {
      if (!stopped) return;
      stopped = false;
      tick();
    },
    stop() {
      stopped = true;
      if (timer) clearTimeout(timer);
      timer = null;
    },
    restart() {
      this.stop();
      this.start();
    },
    async once() {
      try {
        await task();
        failures = 0;
      } catch (err) {
        failures = Math.min(failures + 1, 6);
      }
    },
    get failures() {
      return failures;
    },
    get running() {
      return !stopped;
    },
  };
}
