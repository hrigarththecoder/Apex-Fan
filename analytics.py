"""Deterministic tools. Input time is measured from the common replay start."""
from bisect import bisect_right
from math import ceil
import json
from typing import Literal
from pydantic import BaseModel,ConfigDict,Field
from .providers.history import archive,ROOT
from functools import lru_cache

class Params(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    race: str=Field(default='monza-2024',pattern='^[a-z-]{3,20}-[0-9]{4}$')
    t: float=Field(default=180,ge=0,le=20000)
    driver:str=Field(default='LEC',pattern='^[A-Z]{3}$')
    other:str=Field(default='PIA',pattern='^[A-Z]{3}$')
    stand:int=Field(default=1,ge=0,le=4)
    stops:int=Field(default=1,ge=0,le=3)
    tyre:Literal['soft','medium','hard','inter','wet']='medium'
    condition:Literal['dry','rain','sc','vsc','red']='dry'
    wear:float=Field(default=.04,ge=0,le=.3)
    loss:float=Field(default=23,ge=0,le=60)
    traffic:float=Field(default=0,ge=0,le=10)
    penalty:int=Field(default=0,ge=0,le=60)
    q:int=Field(default=2,ge=1,le=2)
    improvement:int=Field(default=50,ge=0,le=1000)
    margin:int=Field(default=50,ge=0,le=1000)
    term:str=Field(default='Undercut',max_length=80)
    language:Literal['en','hi']='en'

@lru_cache(maxsize=8)
def glossary():
    return json.loads((ROOT/'android/app/src/main/assets/terms.json').read_text(encoding='utf8'))

class Engine:
    def __init__(self,p:Params):
        self.p=p
        drivers,self.traces,self.path,self.flags=archive(p.race)
        self.ds={d['c']:d for d in drivers}
        if p.driver not in self.ds:raise ValueError('Unknown driver')
        self.end=max(d['a'][-1] for d in drivers)
        self.laps=max(len(d['a'])-1 for d in drivers)
        self.t=min(self.end,p.t)
        self.cars=self.state(self.t)
        self.car=next(c for c in self.cars if c['code']==p.driver)
        self.d=self.ds[p.driver]
    def state(self,elapsed):
        out=[]
        for c,d in self.ds.items():
            a=d['a'];k=bisect_right(a,elapsed)-1
            done=k==len(a)-1
            pct=0 if done else (elapsed-a[k])/(a[k+1]-a[k])
            out.append(dict(code=c,completed=k,fraction=round(pct,7),stops=[n for n in d['pit'] if n<=k],
                compound=next((x[1] for x in reversed(d['ty']) if x[0]<=k+1),None),status=d['status'] if done else 'running'))
        def key(c):
            d=self.ds[c['code']]
            if elapsed>=self.end:return d['finish']
            if elapsed==0:return d['grid']
            return (-c['completed']-c['fraction'],d['a'][c['completed']])
        return [dict(c,position=i+1) for i,c in enumerate(sorted(out,key=key))]
    def get_race_state(self):
        return dict(mode='HISTORICAL',clock=self.t,order=self.cars,positions='interpolated' if self.t<self.end else 'classified',
          messages=[x for x in self.flags if x[0]<=self.cars[0]['completed']+1])
    def get_driver_status(self):return self.car
    def get_pit_history(self):return {c['code']:c['stops'] for c in self.cars}
    def calculate_gap(self):
        b=next((x for x in self.cars if x['code']==self.p.other),None)
        if not b:raise ValueError('Other driver unavailable')
        k=min(self.car['completed'],b['completed'])
        return dict(crossing=k,seconds=round(self.d['a'][k]-self.ds[b['code']]['a'][k],3) if k else None)
    def compare_drivers(self):
        return dict(drivers=[x for x in self.cars if x['code'] in (self.p.driver,self.p.other)],gap=self.calculate_gap())
    def analyse_lap_times(self):
        a=self.d['a'][:self.car['completed']+1]
        return dict(seconds=[round(y-x,3) for x,y in list(zip(a,a[1:]))[-5:]],cause=None)
    def estimate_arrival(self):
        if not self.path:raise ValueError('No stand geometry')
        fraction=[0,22,81,124,166][self.p.stand]/180
        rows=[]
        for c in self.cars:
            d=self.ds[c['code']];a=d['a'];k=c['completed']
            if k>=len(a)-1:continue
            n=k+int(c['fraction']>fraction+1e-7)
            if n+int(fraction>0)>=len(a):continue
            eta=a[n]+(fraction*(a[n+1]-a[n]) if fraction else 0)-self.t
            pit=k+1 in d['pit'] or n+1 in d['pit']
            rows.append(dict(code=d['c'],seconds=round(max(0,eta),2),margin=14 if pit else max(2,ceil(eta*.1)),pit=pit))
        return dict(method='retrospective replay estimate',next_five=sorted(rows,key=lambda x:x['seconds'])[:5],driver=next((x for x in rows if x['code']==self.p.driver),None))
    def simulate_strategy(self):
        p=self.p;k=self.car['completed'];n=self.laps-k
        if not n or len(self.d['a'])-1<self.laps or p.stops>n:raise ValueError('Select earlier lap and full-distance driver')
        age=k-(self.car['stops'] or [0])[-1]
        tyre=['soft','medium','hard','inter','wet'].index(p.tyre)
        stops=[int(n*i/p.stops+.5) for i in range(p.stops)]
        delta=float(p.penalty);trace=[];start=0
        for i in range(n):
            if i in stops:
                start=i
                delta+=p.loss*({'sc':12/23,'vsc':.7,'red':0}.get(p.condition,1) if i==0 else 1)
            if stops:
                wet=p.condition=='rain'
                weather=[0,0,0,-6 if wet else 3,-5 if wet else 5][tyre]
                delta+=[-.8,-.4,0,0,0][tyre]+p.wear*((i-start)*[3,1.6,1,1,1][tyre]-age-i)+weather+p.traffic
            trace.append(round(delta,4))
        pos=1+sum(d!=self.d and len(d['a'])==self.laps+1 and d['a'][-1]<self.d['a'][-1]+delta for d in self.ds.values())
        return dict(mode='SIMULATION',delta=trace[-1],curve=trace,position=pos,age=age,stops_after=[k+i for i in stops],
                    assumptions='Hard tyre baseline, fixed rivals, historical finish plus marginal change. No probability claim.')
    def calculate_championship(self):
        pts=[25,18,15,12,10,8,6,4,2,1]+[0]*14
        scores={c['code']:self.ds[c['code']]['p']+(self.ds[c['code']]['pts'] if self.t>=self.end else pts[i]) for i,c in enumerate(self.cars)}
        return dict(scope='entered drivers, ties unresolved',projection=sorted(scores.items(),key=lambda x:-x[1]))
    def predict_qualifying_cutoff(self):
        p=self.p;q=p.q-1;limit=(15,10)[q]
        a=sorted(round(d['q'][q]*1000) for d in self.ds.values() if d['q'][q])
        if len(a)<=limit:raise ValueError('Incomplete qualifying data')
        cut=a[limit-1];target=cut-p.improvement-p.margin
        return dict(unit='ms',observed=cut,estimated=cut-p.improvement,target=target,required=max(0,a[limit]-target),probability=None)
    def retrieve_regulation(self):
        item=next((x for x in glossary() if x[0].casefold()==self.p.term.casefold()),None)
        return dict(glossary=item[1 if self.p.language=='en' else 2] if item else None,official_decision=None,
            source='Educational glossary only. No regulatory ruling inferred.')
TOOLS={name for name in vars(Engine) if not name.startswith('_') and name!='state'}

