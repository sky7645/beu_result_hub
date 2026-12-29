const form = document.getElementById("resultForm");
const registrationInput = document.getElementById("registrationNumber");
const consentInput = document.getElementById("studentConsent");
const statusText = document.getElementById("status");
const submitButton = document.getElementById("getResult");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const registrationNumber = registrationInput.value.trim();

  if (!/^\\d{11}$/.test(registrationNumber)) {
    statusText.textContent = "Enter a valid 11-digit BEU registration number.";
    return;
  }
  if (!consentInput.checked) {
    statusText.textContent = "Please give consent before submitting your result request.";
    return;
  }

  submitButton.disabled = true;
  statusText.textContent = "Checking result availability…";
  try {
    const response = await fetch("/api/student/result", {
      method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({
        registration_number: registrationNumber,
        consent: true,
        consent_version: "1.0"
      })
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.detail || "Result retrieval is not available yet.");
    statusText.textContent = payload.message || "Result processed.";
  } catch (error) {
    statusText.textContent = error.message;
  } finally {
    submitButton.disabled = false;
  }
});