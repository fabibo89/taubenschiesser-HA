# Release 0.0.13 – Schuss: Wasser und Blitz

**Veröffentlichungsdatum**: 18.12.2026

Dieses Dokument fasst die Änderungen seit **v0.0.12** zusammen.

---

## Home-Assistant-Integration

### Neue Schalter pro Gerät

| Switch | Entity-Suffix | Cloud-Feld | Standard |
|--------|---------------|------------|----------|
| **Schuss: Wasser** | `_shoot_use_water` | `shootUseWater` | an |
| **Schuss: Blitz** | `_shoot_use_flash` | `shootUseFlash` | aus |

Beide speichern in der Cloud und syncen per MQTT an den ESP (`useWaterOnShoot`, `useFlashOnShoot`), wenn MQTT verbunden ist.

### Schuss-Befehl

Der Button **Schießen** und `build_shoot_command()` senden zusätzlich:

- `useWater` (fehlendes Feld = an)
- `useFlash` (fehlendes Feld = aus)

Bestehende Schalter bleiben: **Armed**, **Schuss: Laser nutzen**, **Schuss: Akustische Signale**, **Schuss: Laser blinkt**, **Laser**, **Monitor**.

### Alle Schalter unter Konfiguration

Sämtliche Geräteschalter liegen in der Entity-Kategorie **Konfiguration** und erscheinen nicht mehr unter Steuerung:

- Monitor
- Armed
- Laser (manuell)
- Schuss: Laser nutzen
- Schuss: Akustische Signale
- Schuss: Wasser
- Schuss: Blitz
- Schuss: Laser blinkt

### Metadaten

- **`manifest.json`**: Version **0.0.13**.

---

## Migration von v0.0.12

1. **Integration** auf **0.0.13** aktualisieren (HACS oder `custom_components` kopieren).
2. **Home Assistant neu starten**.
3. Pro Gerät erscheinen **Schuss: Wasser** und **Schuss: Blitz**.
4. Alle Schalter stehen unter **Konfiguration**, nicht unter Steuerung.
5. Backend sollte `shootUseWater` und `shootUseFlash` am Gerät kennen (aktuelle Cloud).

---

## Kurzüberblick

| Thema | Inhalt |
|--------|--------|
| HA | Schalter Wasser und Blitz beim Schuss; alle Schalter unter Konfiguration |
| Cloud | `shootUseWater` (Standard an), `shootUseFlash` (Standard aus) |
| MQTT | `useWaterOnShoot`, `useFlashOnShoot` |
| Version | **0.0.13** |

---

**Git (nur Integration)**: `v0.0.12...HEAD`
