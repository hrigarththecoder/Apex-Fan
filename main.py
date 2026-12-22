import os, time, hmac, json, re, asyncio
from collections import defaultdict,deque
from threading import Lock
from contextlib import asynccontextmanager
from pathlib import Path
from datetime import datetime,timezone
import jwt,httpx
from sqlalchemy import create_engine,select,Column,String,Integer,UniqueConstraint
from sqlalchemy.orm import DeclarativeBase,Session
from sqlalchemy.exc import IntegrityError
from fastapi import FastAPI,HTTPException,Request,WebSocket,WebSocketDisconnect,Depends,Header
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel,Field,ConfigDict,field_validator
from typing import Literal
from .analytics import Engine,Params,TOOLS,glossary
from .providers.history import ROUNDS,DATA

db=create_engine(os.getenv('DATABASE_URL','sqlite:///./apex.db'),pool_pre_ping=True)
class Base(DeclarativeBase):pass
class Approved(Base):
    __tablename__='approved'
    id=Column(Integer,primary_key=True)
    race=Column(String(50),nullable=False)
    lap=Column(Integer,nullable=False)
    text=Column(String(600),nullable=False)
    approved_at=Column(String(40),nullable=False)
    __table_args__=(UniqueConstraint('race','lap','text'),)

class PublicCopy(BaseModel):
    model_config=ConfigDict(extra='forbid',str_strip_whitespace=True)
    race:Literal['monza-2024']
    lap:Literal[38]
    text:str=Field(min_length=1,max_length=600)
    @field_validator('text')
    @classmethod
    def safe(cls,v):
        if re.search(r'https?:|@|ari:cloud|\b[A-Z][A-Z0-9]+-\d+\b|[<>]',v,re.I):
            raise ValueError('Use public copy only')
        return v

@asynccontextmanager
async def lifespan(app):
    Base.metadata.create_all(db)
    yield
    db.dispose()
app=FastAPI(title='APEX FAN · archive',lifespan=lifespan)
app.add_middleware(GZipMiddleware,minimum_size=600)
clients=defaultdict(deque)
lock=Lock()
def allowed(addr,limit=90):
    now=time.monotonic()
    with lock:
        if len(clients)>4000:
            for k in list(clients):
                if not clients[k] or clients[k][-1]<now-60:del clients[k]
            if addr not in clients and len(clients)>4000:return False
        q=clients[addr]
        while q and q[0]<now-60:q.popleft()
        if len(q)>=limit:return False
        q.append(now)
        return True
@app.middleware('http')
async def limits(req:Request,call_next):
    from fastapi.responses import JSONResponse
    if not allowed(req.client.host):return JSONResponse({'detail':'Rate limited'},429)
    if req.headers.get('content-length','0').isdigit() and int(req.headers.get('content-length','0'))>8192:
        return JSONResponse({'detail':'Request too large'},413)
    return await call_next(req)

keys=jwt.PyJWKClient('https://forge.cdn.prod.atlassian-dev.net/.well-known/jwks.json',timeout=5)
def editor(authorization:str=Header(''),x_apex_key:str=Header('')):
    app_id=os.getenv('FORGE_APP_ARI')
    install=os.getenv('FORGE_INSTALLATION_ARI')
    key=os.getenv('APEX_PUBLISH_KEY','')
    if not app_id or not install or len(key)<32:raise HTTPException(503,'Publishing disabled')
    if not hmac.compare_digest(x_apex_key.encode(),key.encode()) or not authorization.startswith('Bearer '):
        raise HTTPException(401,'Authentication required')
    token=authorization[7:]
    try:
        signing=keys.get_signing_key_from_jwt(token)
        claims=jwt.decode(token,signing.key,algorithms=['RS256'],audience=app_id,
            issuer='forge/invocation-token',options={'require':['exp','iat','aud','iss']})
        if claims.get('app',{}).get('installationId')!=install:raise ValueError()
    except (jwt.exceptions.PyJWTError,ValueError,TypeError,AttributeError):
        raise HTTPException(403,'Invalid Forge invocation')

@app.get('/health')
def health():return {'status':'ok','mode':'historical'}

@app.post('/v1/editor/approve',dependencies=[Depends(editor)])
def approve(data:PublicCopy):
    with Session(db) as s:
        s.add(Approved(**data.model_dump(),approved_at=datetime.now(timezone.utc).isoformat()))
        try:s.commit()
        except IntegrityError:
            s.rollback()
            if not s.scalar(select(Approved).filter_by(**data.model_dump())):raise
    return {'accepted':True}

@app.get('/v1/public/{race}')
def public(race:str):
    with Session(db) as s:
        rows=s.scalars(select(Approved).where(Approved.race==race).order_by(Approved.id.desc()).limit(10))
        return [dict(race=x.race,lap=x.lap,text=x.text,approved_at=x.approved_at) for x in rows]

@app.get('/v1/packs/{race}')
def download(race:str):
    if race not in ROUNDS or not (DATA/(race+'.json')).is_file():raise HTTPException(404,'No pack')
    return FileResponse(DATA/(race+'.json'),media_type='application/json',headers={
        'X-Attribution':'Adapted from Jolpica F1, CC BY-NC-SA 4.0 https://api.jolpi.ca/'})

def analyse(name:str,p:Params):
    if name=='retrieve_verified_explanation':
        try:lap=Engine(p).car['completed']
        except (FileNotFoundError,ValueError):raise HTTPException(422,'Unknown race or driver')
        return [x for x in public(p.race) if lap>=x['lap']]
    if name not in TOOLS:raise HTTPException(404,'Unsupported tool')
    try:return getattr(Engine(p),name)()
    except (FileNotFoundError,ValueError,KeyError) as e:raise HTTPException(422,'Unavailable race, driver or timing context') from e

@app.post('/v1/tools/{name}')
def tool(name:str,p:Params):return analyse(name,p)

class Question(BaseModel):
    model_config=ConfigDict(extra='forbid')
    question:str=Field(min_length=1,max_length=240)
    context:Params
    provider:bool=False

def route_question(q):
    for regex,name in [
        ('approach|grandstand|पास','estimate_arrival'),('compar','compare_drivers'),('gap|अंतर','calculate_gap'),
        ('pace|last|losing','analyse_lap_times'),('what if|simulate','simulate_strategy'),('qualif|q3','predict_qualifying_cutoff'),
        ('points|champion','calculate_championship'),('approv|verified','retrieve_verified_explanation'),
        ('pit|stay|पिट','get_pit_history'),('driver|tyre|tire|स्थिति','get_driver_status')]:
        if re.search(regex,q,re.I):return name
    return 'get_race_state'
def select_tool(q):
    # Optional OpenAI-compatible endpoint selects a read-only tool. It never supplies numbers.
    url=os.getenv('LLM_URL','');key=os.getenv('LLM_KEY');model=os.getenv('LLM_MODEL')
    if not url.startswith('https://') or not key or not model:return None
    choices=sorted(TOOLS|{'retrieve_verified_explanation'})
    try:
        result=httpx.post(url,timeout=7,headers={'Authorization':'Bearer '+key},json={
          'model':model,'messages':[{'role':'user','content':q}],'tool_choice':'required',
          'tools':[{'type':'function','function':{'name':n,'parameters':{'type':'object','properties':{},'additionalProperties':False}}} for n in choices]})
        result.raise_for_status()
        name=result.json()['choices'][0]['message']['tool_calls'][0]['function']['name']
        return name if name in choices else None
    except (httpx.HTTPError,ValueError,KeyError,TypeError,IndexError):return None

@app.post('/v1/ask')
def ask(req:Question):
    p=req.context;q=req.question
    term=next((x[0] for x in glossary() if x[0].casefold() in q.casefold()),None)
    name=select_tool(q) if req.provider and not term else None
    picked=name or route_question(q)
    if term:p=p.model_copy(update={'term':term});picked='retrieve_regulation'
    evidence=analyse(picked,p)
    estimated=picked in {'estimate_arrival','simulate_strategy','predict_qualifying_cutoff','calculate_championship','get_race_state','get_driver_status','compare_drivers'}
    return {'tool':picked,'router':'provider' if name else 'local','evidence':evidence,
      'category':'includes estimates' if estimated else 'archive or calculation',
      'possible':'Staying out avoids another stop but older tyres may lose time.' if picked=='get_pit_history' else None,
      'unknown':'Team intent and unobserved telemetry are unknown.'}

@app.websocket('/v1/replay')
async def replay(ws:WebSocket):
    if not allowed(ws.client.host):return await ws.close(code=1008)
    await ws.accept()
    try:
        raw=await asyncio.wait_for(ws.receive_json(),timeout=10)
        speed=float(raw.pop('speed',1))
        if speed not in (.25,.5,1,2,5,10,20,60):raise ValueError()
        engine=Engine(Params(**raw));start=time.monotonic()
        for _ in range(2400):
            clock=min(engine.end,engine.t+(time.monotonic()-start)*speed)
            await ws.send_json({'mode':'HISTORICAL','clock':clock,'order':engine.state(clock)})
            if clock>=engine.end:break
            await asyncio.sleep(.5)
        await ws.close()
    except WebSocketDisconnect:return
    except (ValueError,TimeoutError,FileNotFoundError,AttributeError,TypeError):await ws.close(code=1008)

