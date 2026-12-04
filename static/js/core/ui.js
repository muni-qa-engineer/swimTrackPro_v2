/**
 * Shared UI helpers, toast alerts, slot conflict checks, and phone status lookups.
 */
(function (global) {
  function ensureToastStack() {
    let stack = document.getElementById('stpToastStack');
    if (!stack) {
      stack = document.createElement('div');
      stack.id = 'stpToastStack';
      stack.className = 'stp-toast-stack';
      document.body.appendChild(stack);
    }
    return stack;
  }

  function showToast(message, type = 'info', duration = 3800) {
    const stack = ensureToastStack();
    const icons = {
      success: 'fa-circle-check text-success',
      warning: 'fa-triangle-exclamation text-warning',
      danger: 'fa-circle-xmark text-danger',
      info: 'fa-circle-info text-info',
    };
    const toast = document.createElement('div');
    toast.className = `stp-toast ${type}`;
    toast.innerHTML = `<i class="fa-solid ${icons[type] || icons.info}"></i><span></span>`;
    toast.querySelector('span').textContent = message;
    stack.appendChild(toast);
    setTimeout(() => {
      toast.style.opacity = '0';
      toast.style.transition = 'opacity 0.25s ease';
      setTimeout(() => toast.remove(), 260);
    }, duration);
  }

  function setButtonLoading(btn, isLoading, loadingText = 'Processing...') {
    if (!btn) return;
    if (isLoading) {
      if (!btn.dataset.origHtml) btn.dataset.origHtml = btn.innerHTML;
      btn.disabled = true;
      btn.innerHTML = `<i class="fa-solid fa-spinner fa-spin me-2"></i>${loadingText}`;
    } else {
      btn.disabled = false;
      if (btn.dataset.origHtml) {
        btn.innerHTML = btn.dataset.origHtml;
      }
    }
  }

  async function checkSlotConflict(params) {
    if (!global.SwimAPI) return { has_conflict: false };
    return global.SwimAPI.post('/api/v1/slots/check-conflict', params);
  }

  async function fetchAvailableSlots(trainerUsername, dateStr, locationStr = '') {
    const qs = new URLSearchParams({
      trainer_username: trainerUsername || 'asdf',
      date: dateStr || '',
      location: locationStr || '',
    });
    return global.SwimAPI.get(`/api/v1/slots/available?${qs.toString()}`);
  }

  async function checkPhoneStatus(phone) {
    return global.SwimAPI.post('/api/v1/auth/check-phone', { phone });
  }

  global.SwimUI = {
    showToast,
    setButtonLoading,
    checkSlotConflict,
    fetchAvailableSlots,
    checkPhoneStatus,
  };
})(window);
