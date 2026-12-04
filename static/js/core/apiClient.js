/**
 * Central API client wrapping fetch with consistent JSON parsing and AJAX headers.
 */
(function (global) {
  async function request(url, options = {}) {
    const headers = Object.assign(
      { 'X-Requested-With': 'XMLHttpRequest' },
      options.headers || {}
    );
    const config = Object.assign({ credentials: 'same-origin' }, options, { headers });

    if (config.body && !(config.body instanceof FormData) && typeof config.body === 'object') {
      headers['Content-Type'] = headers['Content-Type'] || 'application/json';
      config.body = JSON.stringify(config.body);
    }

    const resp = await fetch(url, config);
    let payload = null;
    try {
      payload = await resp.json();
    } catch (_e) {
      payload = { success: resp.ok };
    }
    if (!resp.ok) {
      const errMsg = (payload && (payload.error || payload.message)) || `Request failed (${resp.status})`;
      const err = new Error(errMsg);
      err.status = resp.status;
      err.payload = payload;
      throw err;
    }
    return payload;
  }

  global.SwimAPI = {
    get: (url) => request(url, { method: 'GET' }),
    post: (url, body, headers = {}) => request(url, { method: 'POST', body, headers }),
    del: (url) => request(url, { method: 'DELETE' }),
  };
})(window);
