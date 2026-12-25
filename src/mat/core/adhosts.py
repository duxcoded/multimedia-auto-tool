"""Domains of large advertising networks: a video from one of them is labelled "may be an ad" (``core.pagepick``).

Only networks whose business is advertising. No sites that show films, and no delivery networks that ordinary videos
share. A wrong entry gives a wrong label and nothing else: every video stays in the list and can be chosen.
Reviewed 2026-12-23; goes out with the app.
"""

from __future__ import annotations

AD_HOSTS: frozenset[str] = frozenset({
    # exchanges, servers and video networks
    "2mdn.net", "3lift.com", "adform.net", "adnxs.com", "adsrvr.org", "amazon-adsystem.com", "bidswitch.net",
    "casalemedia.com", "criteo.com", "criteo.net", "doubleclick.net", "flashtalking.com", "fwmrm.net",
    "googleadservices.com", "googlesyndication.com", "innovid.com", "openx.net", "pubmatic.com", "rubiconproject.com",
    "serving-sys.com", "sharethrough.com", "smartadserver.com", "spotxchange.com", "springserve.com",
    "stackadapt.com", "teads.tv", "tremorhub.com", "unrulymedia.com", "yieldmo.com",
    # mobile
    "adcolony.com", "applovin.com", "inmobi.com", "vungle.com",
    # native and pop-up networks
    "adcash.com", "adskeeper.com", "adsterra.com", "clickadu.com", "exdynsrv.com", "exoclick.com", "exosrv.com",
    "hilltopads.net", "juicyads.com", "magsrv.com", "mgid.com", "outbrain.com", "popads.net", "popcash.net",
    "propellerads.com", "revcontent.com", "taboola.com", "trafficjunky.net", "trafficstars.com", "tsyndicate.com",
    # Vietnam
    "admicro.vn", "adtima.vn", "eclick.vn",
})


def is_ad_host(host: str) -> bool:
    """Pure. *host* or a parent domain of it is in the list (``cdn.exoclick.com``, not ``notexoclick.com``)."""
    labels = (host or "").rstrip(".").lower().split(".")
    return any(".".join(labels[i:]) in AD_HOSTS for i in range(len(labels) - 1))


__all__ = ["AD_HOSTS", "is_ad_host"]
