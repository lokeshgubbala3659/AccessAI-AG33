// Both actions are slow enough that a dead-looking button invites a second
// click: scanning waits on Gemini, verifying launches a browser. Disable and
// label on submit so it is obvious something is happening.
document.addEventListener('DOMContentLoaded', function () {
    function setLoadingState(formEl, btnEl, statusText) {
        if (!formEl || !btnEl) return;
        formEl.addEventListener('submit', function () {
            btnEl.disabled = true;
            btnEl.innerHTML =
                '<span class="spinner-border spinner-border-sm me-2" ' +
                'role="status" aria-hidden="true"></span>' + statusText;
        });
    }

    setLoadingState(
        document.getElementById('verify-form'),
        document.getElementById('verify-btn'),
        'Verifying...'
    );

    var auditForm = document.getElementById('scan-form');
    setLoadingState(
        auditForm,
        document.getElementById('scan-btn'),
        'Scanning...'
    );
});