from __future__ import annotations
from typing import Tuple
import pandas as pd


def detect_unadjusted_split_anomaly(df: pd.DataFrame, lookback: int = 85) -> Tuple[bool, str]:
    """
    Bedelsiz sermaye artırımı veya temettü sonrası düzeltilmemiş fiyat serilerinde
    oluşan yapay %10.5 üzeri tek günlük gap'leri tespit eder.
    Pencere en uzun gösterge geriye bakışına (>=80 mum) uyumlu olarak varsayılan 85 gündür.
    """
    if df is None or len(df) < 15:
        return False, ""
    recent = df.tail(max(80, int(lookback)))
    pct = recent["Close"].pct_change().dropna()
    # Serinin ilk 10 işlem günü halka arz / ilk fiyat oluşumu olabilir; bu aralıkta alarm üretme.
    if len(df) <= 10:
        return False, ""
    pct = pct[pct.index.map(lambda ix: df.index.get_loc(ix)) >= 10]
    extreme = pct[pct < -0.105]
    if not extreme.empty:
        dt_str = extreme.index[-1].strftime("%d.%m.%Y")
        drop_pct = float(extreme.iloc[-1]) * 100
        return True, f"{dt_str} tarihinde %{drop_pct:.1f} ani fiyat düşüşü (olası bedelsiz/temettü düzeltme farkı) tespit edildi."
    return False, ""
