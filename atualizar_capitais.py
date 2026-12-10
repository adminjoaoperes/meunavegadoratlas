import json
import re
import socket
import time
import unicodedata
import urllib.request

from shapely.geometry import Point, shape
from shapely.strtree import STRtree

socket.setdefaulttimeout(35)

URL_GB_ADM0 = "https://github.com/wmgeolab/geoBoundaries/raw/main/releaseData/CGAZ/geoBoundariesCGAZ_ADM0.geojson"
ARQUIVO_CACHE_CASCATA = "_cascata_fronteiras.json"
ARQUIVO_ROTULOS = "rotulos_admin.geojson"
ARQUIVO_CAPITAIS_SAIDA = "capitais.geojson"

NOMES_CAPITAL_PT = {
    "algiers": "Argel",
    "ghardaia": "Ghardaia",
    "ouargla": "Ouargla",
    "djelfa": "Djelfa",
    "constantine": "Constantina",
    "m'sila": "M'Sila",
    "msila": "M'Sila",
    "tamanrasset": "Tamanrasset",
    "tindouf": "Tindouf",
    "adrar": "Adrar",
    "bechar": "Bechar",
    "oran": "Orã",
    "tlemcen": "Tremecém",
    "sidibelabbes": "Sidi Bel Abbès",
    "mostaganem": "Mostaganem",
    "mascara": "Mascara",
    "relizane": "Relizane",
    "tiaret": "Tiaret",
    "saida": "Saida",
    "sidi bel abbes": "Sidi Bel Abbès",
    "kinshasa": "Kinshasa",
    "lubumbashi": "Lubumbashi",
    "kananga": "Kananga",
    "mbuji-mayi": "Mbuji-Mayi",
    "bukavu": "Bukavu",
    "goma": "Goma",
    "kisangani": "Kisangani",
    "kindu": "Kindu",
    "kolwezi": "Kolwezi",
    "likasi": "Likasi",
    "luanda": "Luanda",
    "windhoek": "Windhoek",
    "lusaka": "Lusaca",
    "gaborone": "Gaborone",
    "harare": "Harare",
    "pretoria": "Pretória",
    "maputo": "Maputo",
    "dodoma": "Dodoma",
    "paris": "Paris",
    "brasília": "Brasília",
    "brasilia": "Brasília",
    "lisboa": "Lisboa",
    "madrid": "Madri",
}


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
    chave = normalizar_chave(limpo)
    if chave in NOMES_CAPITAL_PT:
        return NOMES_CAPITAL_PT[chave]
    t = re.sub(r"\bSaint\b", "São", limpo, flags=re.IGNORECASE)
    t = re.sub(r"\bSt\.\b", "São", t, flags=re.IGNORECASE)
    if any(ord(ch) > 591 for ch in t):
        t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"\s+", " ", t).strip()


def baixar_json(url, timeout=180):
    for tentativa in range(1, 4):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "AtlasMundialSeculoXXI/20.0"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as e:
            print(f"Retentativa {tentativa}/3 download ({url.rsplit('/', 1)[-1]}): {e}", flush=True)
            time.sleep(2 * tentativa)
    raise RuntimeError(f"Falha ao baixar {url}")


def carregar_contorno_costeiro():
    print("Baixando contorno costeiro global para validação de capitais...", flush=True)
    dados = baixar_json(URL_GB_ADM0, timeout=180)
    geometrias = []
    metadados = []
    for feat in dados.get("features", []):
        geom_raw = feat.get("geometry")
        if not geom_raw:
            continue
        try:
            geom = shape(geom_raw)
            if not geom.is_valid:
                geom = geom.buffer(0)
            if geom.is_empty:
                continue
            if geom.geom_type == "MultiPolygon":
                maior = max(geom.geoms, key=lambda g: g.area)
                pt_int = maior.representative_point()
            else:
                pt_int = geom.representative_point()
            geometrias.append(geom)
            metadados.append({"lat_interna": round(float(pt_int.y), 4), "lng_interna": round(float(pt_int.x), 4)})
        except Exception:
            continue
    arvore = STRtree(geometrias) if geometrias else None
    return geometrias, metadados, arvore


def ajustar_em_terra(lat, lng, geometrias, metadados, arvore):
    lat_f = round(float(lat), 4)
    lng_f = round(float(lng), 4)
    if arvore is None or not geometrias:
        return lat_f, lng_f
    pt = Point(lng_f, lat_f)
    for idx in arvore.query(pt):
        if geometrias[int(idx)].contains(pt):
            return lat_f, lng_f
    melhor_idx = None
    menor_dist = 999.0
    for idx in arvore.query(pt.buffer(0.25)):
        d = geometrias[int(idx)].distance(pt)
        if d < menor_dist:
            menor_dist = d
            melhor_idx = int(idx)
    if melhor_idx is not None:
        geom = geometrias[melhor_idx]
        for raio in (0.02, 0.05, 0.1, 0.2):
            for dx, dy in [(raio, 0), (-raio, 0), (0, raio), (0, -raio), (raio, raio), (-raio, -raio)]:
                cand = Point(lng_f + dx, lat_f + dy)
                if geom.contains(cand):
                    return round(float(cand.y), 4), round(float(cand.x), 4)
        return metadados[melhor_idx]["lat_interna"], metadados[melhor_idx]["lng_interna"]
    return lat_f, lng_f


def gerar_capitais_geojson():
    t0 = time.time()
    print("Lendo cascata validada de _cascata_fronteiras.json...", flush=True)
    with open(ARQUIVO_CACHE_CASCATA, "r", encoding="utf-8") as f:
        cache = json.load(f)

    rotulos_ids_validos = set()
    rotulos_por_pais_nivel = {}
    try:
        with open(ARQUIVO_ROTULOS, "r", encoding="utf-8") as fr:
            dados_r = json.load(fr)
        for feat in dados_r.get("features", []):
            props = feat.get("properties", {})
            rid = props.get("id")
            if rid:
                rotulos_ids_validos.add(rid)
            coords = feat.get("geometry", {}).get("coordinates", [])
            if len(coords) == 2:
                chave = (props.get("pais", ""), int(props.get("nivel", 0)))
                rotulos_por_pais_nivel.setdefault(chave, []).append({
                    "id": rid,
                    "nome": props.get("nome", ""),
                    "lng": float(coords[0]),
                    "lat": float(coords[1]),
                })
    except Exception:
        pass

    paises_validos = set(cache.get("paises_validos", []))
    geometrias, metadados, arvore = carregar_contorno_costeiro()

    features_cap = []
    vistos = set()

    # Capitais nacionais (capital = 1)
    nacionais_por_iso = {}
    for item in cache.get("capitais_nacionais_wd", []) + cache.get("capitais_nacionais_gn", []):
        iso = str(item.get("pais") or item.get("iso") or "").upper()
        if not iso or (paises_validos and iso not in paises_validos):
            continue
        nome_pt = padronizar_nome_capital_pt(item.get("nome", ""))
        if not nome_pt:
            continue
        lat_t, lng_t = ajustar_em_terra(item["lat"], item["lng"], geometrias, metadados, arvore)
        chave_dedup = (iso, 1, normalizar_chave(nome_pt))
        if chave_dedup in vistos or iso in nacionais_por_iso:
            continue
        vistos.add(chave_dedup)
        feat = {
            "type": "Feature",
            "properties": {
                "id": f"cap0_{iso}",
                "nome": nome_pt,
                "pais": iso,
                "nivel": 0,
                "capital": 1,
            },
            "geometry": {"type": "Point", "coordinates": [lng_t, lat_t]},
        }
        nacionais_por_iso[iso] = feat
        features_cap.append(feat)

    # Capitais regionais sincronizadas com rotulos_admin.geojson
    for item in cache.get("capitais_regionais", []):
        iso = str(item.get("pais") or "").upper()
        if not iso or (paises_validos and iso not in paises_validos):
            continue
        ref_rotulo = item.get("ref_rotulo", "")
        if rotulos_ids_validos and ref_rotulo and ref_rotulo not in rotulos_ids_validos:
            continue
        nivel_reg = int(item.get("nivel", 1))
        nivel_cap = int(item.get("capital", nivel_reg + 1))
        nome_pt = padronizar_nome_capital_pt(item.get("nome", ""))
        if not nome_pt:
            continue
        lat_t, lng_t = ajustar_em_terra(item["lat"], item["lng"], geometrias, metadados, arvore)
        chave_dedup = (iso, nivel_cap, ref_rotulo or normalizar_chave(nome_pt), normalizar_chave(nome_pt))
        if chave_dedup in vistos:
            continue
        vistos.add(chave_dedup)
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
            "geometry": {"type": "Point", "coordinates": [lng_t, lat_t]},
        })

    features_cap.sort(key=lambda x: (x["properties"]["capital"], x["properties"]["pais"], x["properties"]["nome"]))
    with open(ARQUIVO_CAPITAIS_SAIDA, "w", encoding="utf-8") as out:
        json.dump({"type": "FeatureCollection", "features": features_cap}, out, ensure_ascii=False, separators=(",", ":"))

    resumo_cap = {c: sum(1 for f in features_cap if f["properties"]["capital"] == c) for c in (1, 2, 3, 4)}
    duracao = round(time.time() - t0, 1)
    print(f"Concluído v20.0 em {duracao}s: {len(features_cap)} capitais salvas em {ARQUIVO_CAPITAIS_SAIDA} {resumo_cap}.", flush=True)


if __name__ == "__main__":
    gerar_capitais_geojson()
