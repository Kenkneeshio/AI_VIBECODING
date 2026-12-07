# 🔴 LED Blinker — Clignotant à LED à base du NE555 (Altium Designer)

Projet de conception électronique complet : un **clignotant à LED** construit autour du
célèbre timer **NE555** monté en configuration **astable**, entièrement conçu sous
**Altium Designer** (schéma, circuit imprimé et modèle 3D).

Ce dépôt accompagne un rapport pédagogique décrivant, de A à Z, le flux de conception
assistée par ordinateur (CAO) : de la création du projet à l'importation d'un composant
externe, jusqu'au routage et à la visualisation 3D.

> Réalisé par **Noureddine**.

---

## 🧭 Aperçu du projet

Le NE555 en mode astable génère un signal rectangulaire qui fait clignoter une LED. La
fréquence de clignotement est donnée par :

```
f ≈ 1.44 / ((R1 + 2·R2) · C1)
```

Avec les valeurs choisies (R1 = 1 kΩ, R2 = 10 kΩ, C1 = 10 µF), on obtient un
clignotement de quelques hertz, bien visible à l'œil.

### Schéma électrique

![Schéma](Images/schema_complet.png)

### Circuit imprimé (vue 2D)

![PCB 2D](Images/pcb_2d.png)

### Rendu 3D

![PCB 3D](Images/pcb_3d.png)

---

## 📦 Liste des composants (BOM)

| Référence | Composant | Valeur | Boîtier |
|-----------|-----------|--------|---------|
| U1 | Timer NE555 | — | PDIP-8 (traversant) |
| R1 | Résistance | 1 kΩ | AXIAL-0.3 |
| R2 | Résistance | 10 kΩ | AXIAL-0.3 |
| R3 | Résistance (limitation LED) | 330 Ω | AXIAL-0.3 |
| C1 | Condensateur polarisé | 10 µF | Radial |
| C2 | Condensateur céramique | 0.01 µF | — |
| D1 | LED | — | — |

---

## 📁 Structure du dépôt

```
.
├── Altium/          Fichiers du projet Altium Designer
│   ├── LED_Blinker.PrjPcb        Fichier projet (à ouvrir en premier)
│   ├── Blinker.SchDoc            Schéma électrique
│   ├── Blinker.PcbDoc            Circuit imprimé
│   └── LED_Blinker.BomDoc        Nomenclature
├── Library/         Bibliothèques de composants
│   ├── NE555PE4.IntLib           Composant NE555 (importé depuis SnapEDA)
│   └── Miscellaneous Devices.IntLib
├── Docs/            Documentation
│   └── Rapport_NE555_Altium_Noureddine.pdf
├── Images/          Captures et figures
├── .gitignore
├── LICENSE
└── README.md
```

---

## 🚀 Comment ouvrir le projet

1. Installez **Altium Designer** (version 25.x recommandée).
2. Clonez ou téléchargez ce dépôt.
3. Installez les bibliothèques du dossier `Library/` via le panneau
   **Components → File-based Libraries Preferences → Install from file**.
4. Ouvrez `Altium/LED_Blinker.PrjPcb`.
5. Ouvrez le schéma `Blinker.SchDoc` puis le circuit imprimé `Blinker.PcbDoc`.

---

## 🛠️ Étapes de conception résumées

1. Création du projet PCB
2. Importation du composant externe **NE555PE4** depuis [SnapEDA](https://www.snapeda.com)
3. Saisie du schéma
4. Câblage du montage astable
5. Validation (compilation)
6. Attribution des empreintes
7. Transfert vers le circuit imprimé
8. Définition du contour de carte et placement
9. Visualisation 3D

Le détail complet figure dans le [rapport PDF](Docs/Rapport_NE555_Altium_Noureddine.pdf).

---

## 📚 Prochaines étapes

- [ ] Routage complet des pistes de cuivre
- [ ] Vérification des règles de conception (DRC)
- [ ] Génération des fichiers de fabrication (Gerber + perçage)
- [ ] Commande de la carte chez un fabricant (JLCPCB, PCBWay…)

---

## 📄 Licence

Ce projet est distribué sous licence **MIT** — voir le fichier [LICENSE](LICENSE).
