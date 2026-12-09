const form = document.querySelector("#cloud-login");
const pairing = document.querySelector("#pairing-fields");
const errorHost = document.querySelector("#login-error");
form.elements.code.required = !pairing.hidden;

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  const submit = event.submitter;
  submit.disabled = true;
  errorHost.hidden = true;
  try {
    const response = await fetch(new URL("api/cloud-login", document.baseURI), {
      method: "POST", credentials: "same-origin", cache: "no-store",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: form.elements.username.value, code: (form.elements.code.value || "").trim() }),
    });
    if (response.ok) {
      location.reload();
      return;
    }
    const { detail } = await response.json().catch(() => ({}));
    throw new Error(typeof detail === "string" ? detail : "登录失败，请重试。");
  } catch (error) {
    errorHost.textContent = error.message;
    errorHost.hidden = false;
    submit.disabled = false;
  }
});
