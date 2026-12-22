"""On-demand local research adapters. No live or broadcast credentials."""
from pathlib import Path
import time
import httpx

class OpenHistory:
    def __init__(self):self.last=0.
    def read(self,session:int,driver:int,kind='laps'):
        if kind not in ('laps','car_data','location','stints') or session not in (9586,9590) or not 1<=driver<=99:
            raise ValueError('Only archived Monza sessions')
        time.sleep(max(0,2.1-(time.monotonic()-self.last)))
        self.last=time.monotonic()
        r=httpx.get('https://api.openf1.org/v1/'+kind,params={'session_key':session,'driver_number':driver},timeout=35)
        r.raise_for_status()
        return r.json()

def fast_lap(code,cache:Path):
    import fastf1
    cache.mkdir(parents=True,exist_ok=True)
    fastf1.Cache.enable_cache(str(cache))
    session=fastf1.get_session(2024,16,'Q')
    session.load(weather=False,messages=False)
    lap=session.laps.pick_drivers(code).pick_fastest()
    return lap.get_car_data().add_distance()[['Distance','Time','Speed','Brake','Throttle','nGear','RPM']]

def distance_delta(a,b):
    import numpy as np
    from scipy.interpolate import PchipInterpolator
    curves=[]
    for df in (a,b):
        clean=df.dropna(subset=['Distance','Time']).drop_duplicates('Distance').sort_values('Distance')
        if len(clean)<2:raise ValueError('Not enough samples')
        d=clean.Distance.to_numpy()
        t=clean.Time.dt.total_seconds().to_numpy()
        if (np.diff(t)<0).any():raise ValueError('Time is not monotone')
        curves.append(PchipInterpolator((d-d[0])/(d[-1]-d[0]),t-t[0]))
    u=np.linspace(0,1,201)
    return u,curves[0](u)-curves[1](u)
