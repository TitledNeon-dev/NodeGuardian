(() => {
  const card = document.getElementById('login-card');
  const form = document.getElementById('login-form');
  const btn = document.getElementById('login-btn');
  const errorEl = document.getElementById('login-error');
  const inputs = Array.from(document.querySelectorAll('.otp-digit'));

  const getCode = () => inputs.map((i) => i.value.trim()).join('');

  async function submitCode() {
    const code = getCode();
    if (code.length < 6) {
      errorEl.textContent = 'Введите все 6 цифр кода.';
      return;
    }
    errorEl.textContent = '';
    btn.disabled = true;
    btn.textContent = 'Проверяю код…';

    try {
      await window.UI.api('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ code }),
      });
      location.href = window.UI.url('/');
    } catch (err) {
      errorEl.textContent = err.message || 'Неверный или просроченный код.';
      card.classList.remove('shake');
      void card.offsetWidth;
      card.classList.add('shake');
      inputs.forEach((i) => { i.value = ''; });
      inputs[0].focus();
      btn.disabled = false;
      btn.textContent = 'Войти в панель →';
    }
  }

  inputs.forEach((input, idx) => {
    input.addEventListener('input', () => {
      const digits = input.value.replace(/\D/g, '');
      if (digits.length > 1) {
        digits.slice(0, 6).split('').forEach((d, offset) => {
          if (inputs[offset]) inputs[offset].value = d;
        });
        const next = Math.min(digits.length, 5);
        inputs[next].focus();
        if (getCode().length === 6) submitCode();
        return;
      }
      input.value = digits;
      if (digits && inputs[idx + 1]) {
        inputs[idx + 1].focus();
      }
      if (getCode().length === 6) submitCode();
    });

    input.addEventListener('keydown', (e) => {
      if (e.key === 'Backspace' && !input.value && inputs[idx - 1]) {
        inputs[idx - 1].focus();
      }
    });

    input.addEventListener('paste', (e) => {
      const pasted = (e.clipboardData?.getData('text') || '').replace(/\D/g, '');
      if (pasted.length >= 6) {
        e.preventDefault();
        pasted.slice(0, 6).split('').forEach((d, i) => { inputs[i].value = d; });
        inputs[5].focus();
        submitCode();
      }
    });
  });

  form.addEventListener('submit', (e) => {
    e.preventDefault();
    submitCode();
  });
})();
