// CSP(script-src 'self') 때문에 인라인 스크립트 대신 이 파일만 사용한다.
document.addEventListener("click", function (e) {
  var el = e.target.closest("[data-confirm]");
  if (el && !window.confirm(el.getAttribute("data-confirm"))) {
    e.preventDefault();
  }
});

document.addEventListener("submit", function (e) {
  var btn = e.submitter;
  if (btn && btn.hasAttribute("data-busy")) {
    setTimeout(function () {
      btn.disabled = true;
      btn.textContent = btn.getAttribute("data-busy");
    }, 0);
  }
});

document.addEventListener("change", function (e) {
  if (e.target.matches("[data-autosubmit]")) {
    e.target.form.submit();
  }
});
