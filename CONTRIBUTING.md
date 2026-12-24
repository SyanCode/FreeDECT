# Contribuer

```bash
git clone https://github.com/SyanCode/FreeDECT && cd FreeDECT
python3 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
freedect demo      # l'app, avec une ligne simulée
pytest             # sans matériel
```

Deux tests demandent un peu plus :

- **Asterisk** (`apt install asterisk`) : lancé tout seul s'il est installé, ignoré sinon.
- **Chromium** : `playwright install chromium`, puis `FREEDECT_BROWSER_TESTS=1 pytest`.

**Tu as une passerelle ?** Le plus utile est un retour d'essai : modèle de Freebox, modèle et firmware de la passerelle, ce qui marche ou non. Ouvre une issue avec les logs de `freedect serve`, en masquant les numéros.

Pour une modification : une pull request par sujet, avec un test quand le comportement change.

FreeDECT ne fera pas d'écoute radio DECT ni d'émission radio hors norme. Les contributions dans ce sens seront refusées.
