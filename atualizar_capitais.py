import json
import re
import time
import unicodedata

ARQUIVO_CACHE_CASCATA = "_cascata_fronteiras.json"
ARQUIVO_ROTULOS = "rotulos_admin.geojson"
ARQUIVO_CAPITAIS_SAIDA = "capitais.geojson"


def reparar_mojibake_utf8(texto):
    if not texto:
        return ""
    s = str(texto)
    if "Ã" in s or "Â" in s or "â" in s:
        for enc in ("latin-1", "cp1252"):
            try:
                tentativa = s.encode(enc).decode("utf-8")
                if tentativa and "Ã" not in tentativa:
                    s = tentativa
                    break
            except Exception:
                pass
    return re.sub(r"\s+", " ", s.replace("\ufffd", "")).strip()


def normalizar_chave(texto):
    s = reparar_mojibake_utf8(texto)
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9']", "", s.lower()).replace("k", "c").replace("y", "i")


def padronizar_nome_capital_pt(nome):
    limpo = reparar_mojibake_utf8(nome)
    if not limpo:
        return ""
    t = re.sub(r"\bSaint\b", "São", limpo, flags=re.IGNORECASE)
    t = re.sub(r"\bSt\.\b", "São", t, flags=re.IGNORECASE)
    if any(ord(ch) > 591 for ch in t):
        t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", t).strip()


def gerar_capitais_geojson():
    t0 = time.time()
    print("Lendo dados consolidados da fonte única (_cascata_fronteiras.json e rotulos_admin.geojson)...", flush=True)
    with open(ARQUIVO_CACHE_CASCATA, "r", encoding="utf-8") as f:
        cache = json.load(f)

    rotulos_por_id = {}
    with open(ARQUIVO_ROTULOS, "r", encoding="utf-8") as fr:
        dados_r = json.load(fr)
    for feat in dados_r.get("features", []):
        props = feat.get("properties", {})
        rid = props.get("id")
        if rid:
            coords = feat.get("geometry", {}).get("coordinates", [])
            rotulos_por_id[rid] = {
                "nome": props.get("nome", ""),
                "pais": props.get("pais", ""),
                "nivel": int(props.get("nivel", 0)),
                "lng": round(float(coords[0]), 4) if len(coords) == 2 else 0.0,
                "lat": round(float(coords[1]), 4) if len(coords) == 2 else 0.0,
            }

    features_cap = []
    vistos = set()
    refs_cobertas = set()
    paises_com_capital_n0 = set()

    # 1. Capitais nacionais (nivel = 0, capital = 1)
    for item in cache.get("capitais_nacionais", []):
        iso = str(item.get("pais") or item.get("iso") or "").upper()
        if not iso or iso in paises_com_capital_n0:
            continue
        nome_pt = padronizar_nome_capital_pt(item.get("nome", ""))
        if not nome_pt:
            continue
        lat_f = round(float(item["lat"]), 4)
        lng_f = round(float(item["lng"]), 4)
        paises_com_capital_n0.add(iso)
        vistos.add((iso, 1, normalizar_chave(nome_pt)))
        features_cap.append({
            "type": "Feature",
            "properties": {
                "id": f"cap0_{iso}",
                "nome": nome_pt,
                "pais": iso,
                "nivel": 0,
                "capital": 1,
            },
            "geometry": {"type": "Point", "coordinates": [lng_f, lat_f]},
        })

    # 2. Capitais regionais vinculadas aos rótulos (nivel = 1..3, capital = 2..4)
    for item in cache.get("capitais_regionais", []):
        iso = str(item.get("pais") or "").upper()
        ref_rotulo = item.get("ref_rotulo", "")
        if ref_rotulo and ref_rotulo not in rotulos_por_id:
            continue
        nivel_reg = int(item.get("nivel", 1))
        nivel_cap = int(item.get("capital", nivel_reg + 1))
        nome_pt = padronizar_nome_capital_pt(item.get("nome", ""))
        if not nome_pt and ref_rotulo in rotulos_por_id:
            nome_pt = padronizar_nome_capital_pt(rotulos_por_id[ref_rotulo]["nome"].title())
        if not nome_pt:
            continue
        lat_f = round(float(item["lat"]), 4)
        lng_f = round(float(item["lng"]), 4)
        chave_dedup = (iso, nivel_cap, ref_rotulo or normalizar_chave(nome_pt), normalizar_chave(nome_pt))
        if chave_dedup in vistos:
            continue
        vistos.add(chave_dedup)
        if ref_rotulo:
            refs_cobertas.add(ref_rotulo)
        features_cap.append({
            "type": "Feature",
            "properties": {
                "id": item.get("id") or f"cap{nivel_reg}_{iso}_{len(features_cap)}",
                "ref_rotulo": ref_rotulo,
                "nome": nome_pt,
                "pais": iso,
                "nivel": nivel_reg,
                "capital": nivel_cap,
            },
            "geometry": {"type": "Point", "coordinates": [lng_f, lat_f]},
        })

    # 3. Auditoria final: garante 100% de cobertura — nenhuma região administrativa real fica sem capital
    for rid, rinfo in rotulos_por_id.items():
        iso = str(rinfo.get("pais") or "").upper()
        nivel_reg = int(rinfo.get("nivel", 0))
        if nivel_reg <= 0 or rid in refs_cobertas:
            continue
        nome_pt = padronizar_nome_capital_pt(rinfo.get("nome", "").title())
        if not nome_pt:
            continue
        nivel_cap = nivel_reg + 1
        chave_dedup = (iso, nivel_cap, rid, normalizar_chave(nome_pt))
        if chave_dedup not in vistos:
            vistos.add(chave_dedup)
            features_cap.append({
                "type": "Feature",
                "properties": {
                    "id": f"cap_garantida_{rid}",
                    "ref_rotulo": rid,
                    "nome": nome_pt,
                    "pais": iso,
                    "nivel": nivel_reg,
                    "capital": nivel_cap,
                },
                "geometry": {"type": "Point", "coordinates": [rinfo["lng"], rinfo["lat"]]},
            })

    features_cap.sort(key=lambda x: (x["properties"]["capital"], x["properties"]["pais"], x["properties"]["nome"]))
    with open(ARQUIVO_CAPITAIS_SAIDA, "w", encoding="utf-8") as out:
        json.dump({"type": "FeatureCollection", "features": features_cap}, out, ensure_ascii=False, separators=(",", ":"))

    resumo_cap = {c: sum(1 for f in features_cap if f["properties"]["capital"] == c) for c in (1, 2, 3, 4)}
    duracao = round(time.time() - t0, 1)
    print(f"Concluído v23.0 em {duracao}s: {len(features_cap)} capitais salvas em {ARQUIVO_CAPITAIS_SAIDA} {resumo_cap}.", flush=True)


if __name__ == "__main__":
    gerar_capitais_geojson()
