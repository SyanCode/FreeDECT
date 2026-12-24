# FreeDECT

[![CI](https://github.com/SyanCode/FreeDECT/actions/workflows/ci.yml/badge.svg)](https://github.com/SyanCode/FreeDECT/actions/workflows/ci.yml) [![Licence MIT](https://img.shields.io/badge/licence-MIT-10262e)](LICENSE)

**Ton numéro fixe Freebox, dans le navigateur.** Quelqu'un appelle le 09, ton PC sonne, tu décroches et tu parles. Sans téléphone fixe.

![Un appel entrant dans FreeDECT, avec le journal des appels](docs/screenshot.png)

> [!IMPORTANT]
> **Preuve de concept.** Le logiciel est testé de bout en bout, mais avec une ligne simulée et avec Asterisk. Il n'a pas encore été essayé avec une vraie passerelle branchée sur une vraie Freebox. [Le détail](#ce-qui-est-prouvé).

## Essayer en une minute, sans matériel

Il te faut Python 3.11+.

```bash
pipx install git+https://github.com/SyanCode/FreeDECT
freedect demo
```

Ouvre <http://localhost:8790> et clique sur « Simuler un appel ». Le correspondant joue une mélodie, puis te renvoie ta voix en écho.

## Ce que ça fait

- **Tous tes écrans sonnent**, avec le numéro ou le nom de l'appelant.
- **Un appel passe d'un appareil à l'autre** : décroche sur le PC, clique sur « Reprendre ici » depuis le téléphone.
- **Répondeur** qui enregistre les messages. Tu peux reprendre l'appel pendant que la personne parle.
- **Démarchage repéré** grâce aux préfixes réservés par l'Arcep, avec un mode silencieux.
- **Appels sortants**, touches pour les serveurs vocaux, journal et contacts.
- **Numéros surtaxés et internationaux bloqués** par défaut.

## Comment ça marche

```mermaid
flowchart LR
    A["Freebox<br/>prise téléphone"] -- "câble RJ11" --> B["Passerelle FXO<br/>HT813"]
    B -- "SIP + RTP<br/>réseau local" --> C["FreeDECT<br/>sur ton serveur"]
    C -- "WebSocket" --> D["Navigateurs"]
```

**Pourquoi « DECT » s'il n'y a pas de radio ?** L'idée de départ était de faire passer le PC pour un combiné sans fil DECT. Je n'ai pas trouvé de matériel DECT courant pour PC avec un logiciel libre capable de s'inscrire comme combiné sur une base. La prise téléphone de la box donne accès à la même ligne, avec du matériel du commerce. Le SIP de Free aurait été plus simple, mais [il a été arrêté fin 2018](https://www.freenews.fr/freenews-edition-nationale-299/telephonie-7/free-met-fin-a-son-service-telephonique-sip).

## Brancher sa vraie ligne

### 1. Le matériel

Une **Grandstream HT813** (environ 45 € neuve) et un câble RJ11. La passerelle doit avoir un port **FXO** : les HT801, HT802 et HT812 n'en ont pas et ne conviennent pas.

Relie la prise téléphone de la Freebox au port **LINE/FXO**, et la passerelle au réseau. Réserve-lui une adresse IP dans Freebox OS.

### 2. La passerelle

Dans son interface web, change d'abord le mot de passe `admin`, puis règle :

| Onglet | Réglage | Valeur |
|---|---|---|
| Basic Settings | Unconditional Call Forward to VOIP | User ID `freebox`, SIP Server : IP de ton serveur, port `5060` |
| FXO Port | Account Active | `Yes` |
| FXO Port | Primary SIP Server | IP de ton serveur |
| FXO Port | SIP User ID | `freebox` |
| FXO Port | SIP Registration | `Yes` |
| FXO Port | Preferred Vocoder | `PCMA` partout |
| FXO Port | Caller ID Scheme | `ETSI-FSK during ringing` |
| FXO Port | Caller ID Transport Type | `Relay via SIP P-Asserted-Identity` |
| FXO Port | Number of Rings | `2` (avec 1, le numéro n'a pas le temps d'arriver) |
| FXO Port | Enable PSTN Disconnect Tone Detection | `Yes` |
| FXO Port | PSTN Disconnect Tone | `f1=440@-30,f2=440@-30,c=500/500;` |
| FXO Port | AC Termination Model | France |
| FXO Port | Stage Method | `1` |

Ces valeurs viennent de deux guides publiés pour la HT813 sur Freebox, [celui de Futur-Tech](https://github.com/Futur-Tech/Grandstream-HT813), testé sur Révolution, et [celui d'ATHEO Informatique](https://github.com/ATHEO-INFORMATIQUE/freepbx-ht813-freebox-voip). Coupe aussi le **SIP ALG** dans Freebox OS s'il est actif.

### 3. FreeDECT

Sur une machine toujours allumée du réseau :

```bash
export FREEDECT_GATEWAY=192.168.1.50
export FREEDECT_PASSWORD='une phrase de passe'
freedect serve
```

Mets un reverse proxy HTTPS devant `127.0.0.1:8790`, avec les WebSockets activés. **Le HTTPS est obligatoire** : sans lui, le navigateur refuse l'accès au micro. Avec [Mas](https://github.com/SyanCode/Mas), crée une app depuis le dépôt et remplis les deux variables.

> [!WARNING]
> **Ne redirige jamais les ports 5060 et 40000-40100 depuis internet.** Seule la page web peut être exposée.
>
> **Garde un autre moyen d'appeler les secours.** FreeDECT dépend du courant, du réseau, du serveur et du navigateur.

## Configuration

| Variable | Défaut | Rôle |
|---|---|---|
| `FREEDECT_GATEWAY` | | IP locale de la passerelle, seule autorisée à parler SIP |
| `FREEDECT_GATEWAY_PORT` | `5062` | Port SIP du port FXO |
| `FREEDECT_PASSWORD` | | Mot de passe de la page, 12 caractères minimum |
| `FREEDECT_DIAL` | `standard` | `off`, `standard` (fixes, mobiles, numéros verts) ou `all`. Les secours passent toujours |
| `FREEDECT_TELEMARKETING` | `ring` | `ring` : sonne avec une alerte. `silent` : répondeur direct |
| `FREEDECT_VOICEMAIL_AFTER` | `25` | Secondes avant le répondeur, `0` pour le couper |
| `FREEDECT_DATA` | `~/.local/share/freedect` | Journal, contacts, messages |
| `FREEDECT_HOST` / `FREEDECT_PORT` | `127.0.0.1` / `8790` | Adresse de la page web |
| `FREEDECT_SIP_HOST` / `FREEDECT_SIP_PORT` | `0.0.0.0` / `5060` | Adresse SIP |
| `FREEDECT_RTP_PORTS` | `40000-40100` | Ports audio |

Pour une annonce de répondeur, dépose `annonce.wav` (mono, 16 bits, 8000 Hz) dans le dossier de données. Sinon, l'appelant entend un carillon puis un bip.

## Ce qui est prouvé

| Vérification | Comment |
|---|---|
| Le son passe dans les deux sens | Un vrai Chromium décroche. Son micro émet 1000 Hz, le correspondant 440 Hz, et le test mesure que chacun reçoit la note de l'autre |
| Le SIP est standard | Asterisk joue la passerelle : appel entrant avec numéro, appel sortant, touches, raccrochage, annulation |
| Le reste tient | Répondeur, transfert entre appareils, second appel occupé, paquets invalides, connexion |
| **Une vraie Freebox avec une vraie HT813** | **Pas encore.** L'écho, le volume et la détection du raccrochage dépendent du matériel |

Tout tourne à chaque modification dans la [CI](https://github.com/SyanCode/FreeDECT/actions). Si tu as le matériel, [ton retour est précieux](CONTRIBUTING.md).

## Sécurité

- Le serveur SIP ignore tout paquet qui ne vient pas de l'adresse de la passerelle. Ce filtre suppose un réseau local de confiance : une machine du réseau peut usurper une adresse.
- La page exige un mot de passe, avec un blocage de 5 minutes après 5 échecs.
- Une autre page ouverte dans ton navigateur ne peut pas piloter la ligne : l'origine est vérifiée.
- Seuls les messages du répondeur sont enregistrés, jamais les conversations.

## Le code

| Fichier | Rôle |
|---|---|
| [`sip.py`](src/freedect/sip.py) | Signalisation SIP, sans dépendance |
| [`rtp.py`](src/freedect/rtp.py), [`audio.py`](src/freedect/audio.py) | Transport du son, codecs G.711, touches |
| [`phone.py`](src/freedect/phone.py) | La ligne, les navigateurs, le répondeur |
| [`web.py`](src/freedect/web.py), [`static/`](src/freedect/static) | Serveur et interface |
| [`sim.py`](src/freedect/sim.py) | La passerelle simulée |

## Licence

[MIT](LICENSE). Projet indépendant, sans lien avec Free, Iliad ni Grandstream. Freebox est une marque de Free.
