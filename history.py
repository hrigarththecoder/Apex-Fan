"""Opt-in personal analysis of non-commercial Jolpica archives."""
from pathlib import Path
import time,json,httpx
from typing import Protocol
from functools import lru_cache

ROUNDS={'abu-dhabi-2021':(2021,22),'singapore-2023':(2023,15),'britain-2024':(2024,12),'monaco-2024':(2024,8),'baku-2024':(2024,17)}
ROOT=Path(__file__).resolve().parents[3]
DATA=ROOT/'data/historical'
class HistoricalDataProvider(Protocol):
    def load(self,race:str)->list: ...
class ReplayDataProvider(Protocol):
    def state(self,elapsed:float)->list: ...
class LiveDataProvider(Protocol):
    def latest(self,session:int)->list: ...
class SimulationDataProvider(Protocol):
    def simulate(self,**params)->dict: ...

class Jolpica:
    def get(self,path):
        cache=DATA/'cache'/path.replace('/','_').replace('?','-')
        cache.parent.mkdir(parents=True,exist_ok=True)
        if not cache.exists():
            for delay in (2,6,15):
                time.sleep(.45)
                r=httpx.get('https://api.jolpi.ca/ergast/f1/'+path,timeout=35,follow_redirects=True)
                if r.status_code not in (429,500,502,503,504):break
                time.sleep(max(delay,int(r.headers.get('Retry-After',0))))
            r.raise_for_status()
            cache.write_text(json.dumps(r.json()))
        return json.loads(cache.read_text())['MRData']
    def load(self,race):
        year,n=ROUNDS[race]
        prefix=f'{year}/{n}/'
        def rows(kind):
            offset=0
            while True:
                obj=self.get(prefix+kind+'.json?limit=100&offset='+str(offset))
                yield obj['RaceTable']['Races'][0]
                offset+=int(obj['limit'])
                if offset>=int(obj['total']):break
        prior=self.get(f'{year}/{n-1}/driverstandings.json')['StandingsTable']['StandingsLists'][0]
        scores={p['Driver']['driverId']:float(p['points']) for p in prior['DriverStandings']}
        def seconds(t):
            m,s=t.split(':')
            return int(m)*60+float(s)
        ds={}
        result=next(rows('results'))
        expected={'abu-dhabi-2021':'yas_marina','singapore-2023':'marina_bay','britain-2024':'silverstone','monaco-2024':'monaco','baku-2024':'baku'}
        if result['Circuit']['circuitId']!=expected[race]:raise ValueError('Unexpected venue for '+race)
        results=result['Results']
        for r in results:
            d=r['Driver'];i=d['driverId']
            ds[i]=dict(c=d['code'],name=d['familyName'],team=r['Constructor']['name'],grid=int(r['grid']) or 21,p=scores.get(i,0),
              a=[0],pit=[],num=int(r['number']),finish=int(r['position']),status=r['status'],pts=float(r['points']),ty=[],q=[None]*3)
        for page in rows('laps'):
            for lap in page['Laps']:
                for item in lap['Timings']:
                    a=ds[item['driverId']]['a']
                    assert len(a)==int(lap['number'])
                    a.append(round(a[-1]+seconds(item['time']),3))
        for page in rows('pitstops'):
            for p in page['PitStops']:ds[p['driverId']]['pit'].append(int(p['lap']))
        for r in next(rows('qualifying'))['QualifyingResults']:
            if r['Driver']['driverId'] in ds:
                ds[r['Driver']['driverId']]['q']=[seconds(r[k]) if ':' in r.get(k,'') else None for k in ('Q1','Q2','Q3')]
        for r in results:
            assert len(ds[r['Driver']['driverId']]['a'])-1==int(r['laps'])
        return [list(ds.values()),[],[],[]]

@lru_cache(maxsize=6)
def archive(key='monza-2024'):
    if key=='monza-2024':
        return json.loads((ROOT/'android/app/src/main/assets/data.js').read_text(encoding='utf8').split('=',1)[1].strip().rstrip(';'))
    if key not in ROUNDS:raise ValueError('Unknown race')
    return json.loads((DATA/(key+'.json')).read_text())

if __name__=='__main__':
    for key in ROUNDS:
        try:
            obj=Jolpica().load(key)
            (DATA/(key+'.json')).write_text(json.dumps(obj,separators=(',',':')))
            (ROOT/'android/app/src/main/assets'/(key+'.json')).write_text(json.dumps(obj,separators=(',',':')))
            print(key,len(obj[0]),sum(len(d['a'])-1 for d in obj[0]),flush=True)
        except Exception as e:print(key,repr(e),flush=True)
