"""
fonlar-mcp: TEFAS verilerini Claude'a sunan MCP sunucusu.

Stdio transport ile çalışır — Claude Desktop / Claude Code lokal makineden bağlanır.
TEFAS public API'sini (https://www.tefas.gov.tr) kullanır, kimlik bilgisi gerektirmez.
"""

import json
import time
from typing import Optional, Dict, Any

from mcp.server.fastmcp import FastMCP

from . import tefas_api as tefas

mcp = FastMCP("fonlar")


PERIYOD_MAP = {
    "hafta": tefas.PERIYOD_HAFTA,
    "1ay": tefas.PERIYOD_1AY,
    "3ay": tefas.PERIYOD_3AY,
    "6ay": tefas.PERIYOD_6AY,
    "1yil": tefas.PERIYOD_1YIL,
    "3yil": tefas.PERIYOD_3YIL,
    "5yil": tefas.PERIYOD_5YIL,
}


# ============================================================
#  TEFAS PLATFORM DURUMU CACHE
# ============================================================
# fonGetiriBazliBilgiGetir TEFAS'ta işlem gören 1000+ fonu döner — bu listede
# olmayan fonlar (TI1, AAK gibi) "TEFAS'ta İşlem Görmüyor" demektir.
# Tek istek 1003 fon getiriyor → 1 saat cache'liyoruz, her tool çağrısında
# tekrar çekme.
_DURUM_CACHE_TTL = 3600  # 1 saat
_durum_cache: Dict[str, Dict[str, Any]] = {}
_durum_cache_time: float = 0.0


def _refresh_durum_cache() -> None:
    """fonGetiriBazliBilgiGetir'i çek, fon → {tefas_durum, fon_unvan, fon_turu, risk}."""
    global _durum_cache, _durum_cache_time
    rows = tefas.fonlar_donemsel_getiri()
    cache: Dict[str, Dict[str, Any]] = {}
    for r in rows:
        kod = (r.get("fonKodu") or r.get("fonKod") or "").upper()
        if not kod:
            continue
        cache[kod] = {
            "tefas_durum": r.get("tefasDurum"),
            "fon_unvan": r.get("fonUnvan"),
            "fon_turu": r.get("fonTurAciklama"),
            "risk_degeri": r.get("riskDegeri"),
            "_full": r,  # diğer alanlara erişmek isteyen tool'lar için
        }
    _durum_cache = cache
    _durum_cache_time = time.time()


def _get_durum(fon_kodu: str) -> Optional[Dict[str, Any]]:
    """Fon'un TEFAS durum kaydını döner. Liste'de yoksa None.

    Cache TTL 1 saat. Cache miss durumunda otomatik refresh.
    """
    if time.time() - _durum_cache_time > _DURUM_CACHE_TTL or not _durum_cache:
        try:
            _refresh_durum_cache()
        except tefas.TefasAPIError:
            return None
    return _durum_cache.get(fon_kodu.upper())


def _tefas_islem_goruyor(fon_kodu: str) -> Optional[bool]:
    """True → TEFAS'ta işlem görüyor. False → görmüyor (listede ama tefasDurum=False).
    None → durum çekilemedi (cache henüz yüklenmemiş ve refresh başarısız).
    """
    if time.time() - _durum_cache_time > _DURUM_CACHE_TTL or not _durum_cache:
        try:
            _refresh_durum_cache()
        except tefas.TefasAPIError:
            return None
    if not _durum_cache:
        return None
    rec = _durum_cache.get(fon_kodu.upper())
    if rec is None:
        # Liste yüklü ama fon listede yok → işlem görmüyor
        return False
    return bool(rec.get("tefas_durum"))


@mcp.tool()
def get_fon_fiyat(fon_kodu: str) -> dict:
    """
    Bir fonun güncel fiyat ve günlük getiri bilgisini döner.

    Args:
        fon_kodu: 3 karakterli TEFAS fon kodu (örn: "AAK", "GO9", "TTE").
    """
    try:
        ozet = tefas.fon_son_iki_fiyat(fon_kodu)
        anlik = tefas.fon_anlik_bilgi(fon_kodu) or {}

        if not ozet and not anlik:
            return {
                "success": False,
                "error": f"{fon_kodu} için veri gelmedi (TEFAS rate-limit veya geçersiz kod)",
            }

        # TEFAS Platform Durumu: bulk listede var ve tefasDurum=True ise
        # işlem görüyor. Listede yoksa görmüyor.
        islem_goruyor = _tefas_islem_goruyor(fon_kodu)

        return {
            "success": True,
            "fon_kodu": (ozet or {}).get("fon_kodu") or fon_kodu.upper(),
            "fon_unvan": anlik.get("fonUnvan"),
            "fon_kategori": anlik.get("fonKategori"),
            "tefasta_islem_goruyor": islem_goruyor,
            "son_tarih": (ozet or {}).get("son_tarih"),
            "son_fiyat": (ozet or {}).get("son_fiyat") or anlik.get("sonFiyat"),
            "onceki_tarih": (ozet or {}).get("onceki_tarih"),
            "onceki_fiyat": (ozet or {}).get("onceki_fiyat"),
            "gunluk_getiri_yuzde": (ozet or {}).get("gunluk_getiri")
            or anlik.get("gunlukGetiri"),
            "portfoy_buyukluk": anlik.get("portBuyukluk"),
            "yatirimci_sayisi": anlik.get("yatirimciSayi"),
            "pay_adedi": anlik.get("payAdet"),
            "kategori_derece": anlik.get("kategoriDerece"),
            "kategori_fon_sayisi": anlik.get("kategoriFonSay"),
            "pazar_payi_yuzde": anlik.get("pazarPayi"),
        }
    except tefas.TefasAPIError as e:
        return {"success": False, "error": f"TEFAS API hatası: {e}"}


@mcp.tool()
def get_fon_fiyat_gecmisi(fon_kodu: str, periyod: str = "1ay") -> dict:
    """
    Fonun günlük fiyat geçmişini döner.

    Args:
        fon_kodu: TEFAS fon kodu.
        periyod: "hafta" | "1ay" | "3ay" | "6ay" | "1yil" | "3yil" | "5yil"
    """
    if periyod not in PERIYOD_MAP:
        return {
            "success": False,
            "error": f"Geçersiz periyod '{periyod}'. Geçerli: {list(PERIYOD_MAP.keys())}",
        }
    try:
        rows = tefas.fon_fiyat_gecmisi(fon_kodu, PERIYOD_MAP[periyod])
        if not rows:
            return {"success": False, "error": f"{fon_kodu} için fiyat geçmişi yok"}
        return {
            "success": True,
            "fon_kodu": fon_kodu.upper(),
            "periyod": periyod,
            "gun_sayisi": len(rows),
            "ilk_tarih": rows[0]["tarih"],
            "son_tarih": rows[-1]["tarih"],
            "ilk_fiyat": rows[0]["fiyat"],
            "son_fiyat": rows[-1]["fiyat"],
            "donem_getiri_yuzde": round(
                (rows[-1]["fiyat"] / rows[0]["fiyat"] - 1) * 100, 2
            )
            if rows[0]["fiyat"]
            else None,
            "veri": [{"tarih": r["tarih"], "fiyat": r["fiyat"]} for r in rows],
        }
    except tefas.TefasAPIError as e:
        return {"success": False, "error": f"TEFAS API hatası: {e}"}


@mcp.tool()
def get_fon_portfoy(fon_kodu: str, tarih: Optional[str] = None) -> dict:
    """
    Bir fonun portföy dağılımını döner (kategori bazlı yüzdeler).

    Args:
        fon_kodu: TEFAS fon kodu.
        tarih: YYYYMMDD formatında. Boş ise son iş günü kullanılır.
    """
    try:
        satir = tefas.fon_portfoy_dagilimi(fon_kodu, tarih)
        if not satir:
            return {"success": False, "error": f"{fon_kodu} için portföy verisi yok"}

        normalize = tefas.portfoy_dagilimi_normalize(satir)
        sirali = sorted(normalize.items(), key=lambda x: x[1], reverse=True)

        return {
            "success": True,
            "fon_kodu": satir.get("fonKodu", fon_kodu.upper()),
            "fon_unvan": satir.get("fonUnvan"),
            "tarih": satir.get("tarih"),
            "dagilim": [{"kategori": k, "yuzde": v} for k, v in sirali],
            "toplam_yuzde": round(sum(normalize.values()), 2),
        }
    except tefas.TefasAPIError as e:
        return {"success": False, "error": f"TEFAS API hatası: {e}"}


@mcp.tool()
def karsilastir_fonlar(fon_1: str, fon_2: str, periyod: str = "1yil") -> dict:
    """
    İki fonun fiyat performansını ve portföy dağılımlarını karşılaştırır.

    Args:
        fon_1: Birinci fon kodu.
        fon_2: İkinci fon kodu.
        periyod: Getiri karşılaştırması için periyod (hafta..5yil).
    """
    if periyod not in PERIYOD_MAP:
        return {
            "success": False,
            "error": f"Geçersiz periyod '{periyod}'. Geçerli: {list(PERIYOD_MAP.keys())}",
        }
    try:
        out: dict = {"success": True, "periyod": periyod, "fonlar": {}}
        for kod in (fon_1, fon_2):
            rows = tefas.fon_fiyat_gecmisi(kod, PERIYOD_MAP[periyod])
            portfoy_satir = tefas.fon_portfoy_dagilimi(kod)
            portfoy = (
                tefas.portfoy_dagilimi_normalize(portfoy_satir) if portfoy_satir else {}
            )

            if rows:
                ilk, son = rows[0], rows[-1]
                getiri = (
                    round((son["fiyat"] / ilk["fiyat"] - 1) * 100, 2)
                    if ilk["fiyat"]
                    else None
                )
            else:
                son = None
                getiri = None

            out["fonlar"][kod.upper()] = {
                "son_fiyat": son["fiyat"] if son else None,
                "son_tarih": son["tarih"] if son else None,
                "donem_getiri_yuzde": getiri,
                "portfoy_dagilim": portfoy,
            }

        p1 = set(out["fonlar"][fon_1.upper()]["portfoy_dagilim"].keys())
        p2 = set(out["fonlar"][fon_2.upper()]["portfoy_dagilim"].keys())
        out["portfoy_karsilastirma"] = {
            "ortak_kategoriler": sorted(p1 & p2),
            f"sadece_{fon_1.upper()}": sorted(p1 - p2),
            f"sadece_{fon_2.upper()}": sorted(p2 - p1),
        }
        return out
    except tefas.TefasAPIError as e:
        return {"success": False, "error": f"TEFAS API hatası: {e}"}


@mcp.tool()
def ara_fon(metin: str, limit: int = 20) -> dict:
    """
    Fon kodu veya ünvanına göre TEFAS'ta fon arar / listeler.

    Bu tool fon listeleme, filtreleme ve keşif için ana giriş noktasıdır.
    Kullanım örnekleri:
    - "Altın fonlarını listele" → ara_fon("altın")
    - "AK Portföy'ün tüm fonları" → ara_fon("AK PORTFÖY")
    - "Hangi BIST 30 fonları var?" → ara_fon("BIST 30")
    - "Teknoloji fonları neler?" → ara_fon("teknoloji")

    Çoklu adımlı sorularda (örn: "altın fonlarının en getirili olanı")
    İLK ADIM olarak bu tool'u çağır, sonra dönen kodları diğer tool'lara
    (donemsel_getiri_ozeti, get_fon_portfoy vb.) besle.

    Args:
        metin: Aranacak kelime/fon kodu (örn: "altın", "AK PORTFÖY", "TTE").
        limit: Dönecek maksimum sonuç sayısı (default 20).
    """
    try:
        rows = tefas.fon_unvan_ara(metin)
        if not rows:
            return {"success": True, "metin": metin, "sayi": 0, "sonuclar": []}
        return {
            "success": True,
            "metin": metin,
            "sayi": len(rows),
            "sonuclar": [
                {
                    "fon_kodu": r.get("fonKodu") or r.get("fonKod"),
                    "fon_unvan": r.get("fonUnvan") or r.get("unvan"),
                    "kurucu": r.get("kurucuAd") or r.get("kurucuKod"),
                }
                for r in rows[:limit]
            ],
        }
    except tefas.TefasAPIError as e:
        return {"success": False, "error": f"TEFAS API hatası: {e}"}


@mcp.tool()
def donemsel_getiri_ozeti(fon_kodu: str) -> dict:
    """
    Bir fonun standart dönemsel getirilerini (1a, 3a, 6a, yb, 1y, 3y, 5y) döner.

    Args:
        fon_kodu: TEFAS fon kodu.
    """
    try:
        rec = _get_durum(fon_kodu)
        if rec is None:
            # Fon TEFAS bulk listesinde yok → işlem görmüyor demektir
            return {
                "success": False,
                "fon_kodu": fon_kodu.upper(),
                "tefasta_islem_goruyor": False,
                "error": f"{fon_kodu.upper()} TEFAS'ta işlem görmüyor — dönemsel getiri tablosunda yok",
            }
        r = rec["_full"]
        return {
            "success": True,
            "fon_kodu": fon_kodu.upper(),
            "fon_unvan": rec["fon_unvan"],
            "fon_turu": rec["fon_turu"],
            "risk_degeri": rec["risk_degeri"],
            "tefasta_islem_goruyor": bool(rec["tefas_durum"]),
            "getiriler_yuzde": {
                "1ay": r.get("getiri1a"),
                "3ay": r.get("getiri3a"),
                "6ay": r.get("getiri6a"),
                "yil_basi": r.get("getiriyb"),
                "1yil": r.get("getiri1y"),
                "3yil": r.get("getiri3y"),
                "5yil": r.get("getiri5y"),
            },
        }
    except tefas.TefasAPIError as e:
        return {"success": False, "error": f"TEFAS API hatası: {e}"}


@mcp.resource("fonlar://periyodlar")
def periyod_listesi() -> str:
    """Desteklenen periyod kodları."""
    return json.dumps(list(PERIYOD_MAP.keys()), ensure_ascii=False)


@mcp.resource("fonlar://kategoriler")
def kategori_listesi() -> str:
    """Portföy dağılımında kullanılan kategori kısa kod → label eşlemesi."""
    return json.dumps(tefas.PORTFOY_KOD_LABEL, ensure_ascii=False, indent=2)


@mcp.prompt()
def fon_analiz_promptu(fon_kodu: str) -> str:
    """Bir fonu analiz etmek için Claude'a verilecek hazır istem."""
    return f"""{fon_kodu} fonunu şu şekilde analiz et:

1. get_fon_fiyat ile güncel fiyat ve günlük getiriyi al
2. donemsel_getiri_ozeti ile 1ay/1yıl/3yıl getirileri çek
3. get_fon_portfoy ile portföy dağılımını gör
4. Türkçe, kısa, bilgilendirici özet sun

ÖNEMLİ: Yatırım tavsiyesi VERME. Sadece veriyi açıkla."""


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
