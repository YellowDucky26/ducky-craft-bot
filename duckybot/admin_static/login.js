// Foutmelding na een mislukte inlogpoging (?fout=...), zonder inline script (CSP).
const reason = new URLSearchParams(location.search).get("fout");
const messages = {
  wachtwoord: "Dat wachtwoord klopt niet.",
  wacht: "Te veel mislukte pogingen. Probeer het over tien minuten opnieuw.",
};
if (messages[reason]) {
  const box = document.getElementById("error");
  box.textContent = messages[reason];
  box.hidden = false;
}
