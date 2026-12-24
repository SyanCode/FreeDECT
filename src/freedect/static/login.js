const code = new URLSearchParams(location.search).get("erreur");
document.getElementById("error").textContent =
  code === "401" ? "Mot de passe incorrect." :
  code === "429" ? "Trop d'essais. Réessaie dans 5 minutes." : "";
