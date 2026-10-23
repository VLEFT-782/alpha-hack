"""Research-only approval-probability toy benchmark. NumPy-only; synthetic labels."""
import csv, json, time
from pathlib import Path
import numpy as np

SEED=42
N=20000
FIELDS=['business_age_months','monthly_revenue','monthly_cost_share','monthly_debt_share','delinquencies_12m','bureau_score','tax_debt','loan_to_revenue','founder_contribution_share','cash_reserve_months','demand_evidence','signed_order_coverage','gross_margin','breakeven_months','stress_runway_months','stress_response_code','import_cost_share','market_growth','base_interest_rate','business_is_new']
OPTIONAL=['business_age_months','bureau_score','founder_contribution_share','cash_reserve_months','demand_evidence','signed_order_coverage','gross_margin','breakeven_months','stress_runway_months','stress_response_code','import_cost_share']

def sig(x): return 1/(1+np.exp(-np.clip(x,-30,30)))

def make_data(n=N, seed=SEED):
    r=np.random.default_rng(seed); new=r.binomial(1,.28,n)
    age=np.where(new==1,0,r.gamma(5,13,n).clip(1,240))
    rev=np.exp(r.normal(np.log(550_000),.9,n)).clip(25_000,15_000_000)
    cost=r.beta(6,3,n)*1.25
    debt=r.beta(1.5,9,n)*.9
    delinq=r.poisson(.22,n).clip(0,5)
    bureau=(r.normal(670,80,n)-delinq*28).clip(300,900)
    tax=r.binomial(1,.09,n)
    loan_to_rev=np.exp(r.normal(-1.0,.8,n)).clip(.05,8)
    equity=r.beta(2,5,n)
    reserve=np.exp(r.normal(np.log(3),.8,n)).clip(.1,24)
    demand=r.choice([0,1,2,3],n,p=[.18,.27,.28,.27]) # none, verbal, LOI/preorder, signed/paid
    order=r.beta(2,5,n)
    margin=r.beta(4,5,n)
    breakeven=np.exp(r.normal(np.log(8),.65,n)).clip(1,36)
    # Resilience to the asked -30% sales shock; action codes: no plan, reduce purchases, defer hiring, other cuts, use reserves, mixed
    action=r.choice([0,1,2,3,4,5],n,p=[.17,.18,.15,.14,.16,.20])
    action_effect=np.array([0,.08,.07,.06,.05,.13])[action]
    monthly_surplus=rev*(1-cost)-rev*debt
    stress_runway=((reserve*rev*.22)+(rev*action_effect))/np.maximum(rev*(cost+.30*.55-1+debt),rev*.04)
    stress_runway=stress_runway.clip(.1,24)
    import_share=r.beta(2,6,n)
    market_growth=r.normal(.025,.10,n).clip(-.35,.35)
    rate=r.normal(.055,.018,n).clip(.005,.14)
    # A hidden but explicit demonstration policy for an approval outcome; this is not learned bank policy.
    eta=(0.20 - 2.4*debt - 1.10*delinq - .95*tax - 1.15*loan_to_rev/2.5
         + 1.65*equity + .12*reserve + .48*(demand>=2) + .48*(demand==3)
         + .80*order + .75*margin - .045*breakeven + .30*(stress_runway>=6)
         + .24*(action>=5) + .40*market_growth - 1.5*import_share*rate/.055
         + .20*(age>24) - .18*new + r.normal(0,.5,n))
    p=sig(eta); y=r.binomial(1,p).astype(np.float32)
    x=np.column_stack([age,rev,cost,debt,delinq,bureau,tax,loan_to_rev,equity,reserve,demand,order,margin,breakeven,stress_runway,action,import_share,market_growth,rate,new]).astype(np.float32)
    # Independently mask optional fields; missing is unknown, not zero. Keep missingness indicators.
    Xfull=x.copy()
    missing=np.zeros_like(x,dtype=np.float32)
    for name in OPTIONAL:
        i=FIELDS.index(name); mask=r.random(n)<(.30 if name in ['founder_contribution_share','cash_reserve_months','stress_runway_months','stress_response_code'] else .16)
        x[mask,i]=np.nan; missing[:,i]=mask
    X=np.column_stack([x,missing]).astype(np.float32)
    return X,Xfull,y,p

def auc_ap(y,p):
    order=np.argsort(-p,kind='mergesort'); ys=y[order]; ps=p[order]; pos=float(y.sum()); neg=len(y)-pos
    ends=np.r_[np.flatnonzero(ps[1:]!=ps[:-1]),len(y)-1]
    tp=np.cumsum(ys)[ends]; fp=(ends+1)-tp
    auc=float(np.trapezoid(np.r_[0,tp/pos,1],np.r_[0,fp/neg,1]))
    ap=float(np.sum(np.diff(np.r_[0,tp/pos])*(tp/(ends+1))))
    return auc,ap

def report(y,p):
    p=np.clip(p,1e-7,1-1e-7); auc,ap=auc_ap(y,p)
    return {'roc_auc':round(auc,4),'pr_auc':round(ap,4),'brier':round(float(np.mean((p-y)**2)),5),'log_loss':round(float(-np.mean(y*np.log(p)+(1-y)*np.log(1-p))),5)}

def prep(Xtr,Xte):
    med=np.nanmedian(Xtr[:,:len(FIELDS)],axis=0); med=np.nan_to_num(med)
    a=np.where(np.isnan(Xtr[:,:len(FIELDS)]),med,Xtr[:,:len(FIELDS)]); b=np.where(np.isnan(Xte[:,:len(FIELDS)]),med,Xte[:,:len(FIELDS)])
    # retain masks after original fields; fit centering/scaling on train only
    mu=a.mean(0); sd=a.std(0); sd[sd<1e-6]=1
    a=(a-mu)/sd; b=(b-mu)/sd
    A=np.nan_to_num(np.column_stack([a,Xtr[:,len(FIELDS):]])); B=np.nan_to_num(np.column_stack([b,Xte[:,len(FIELDS):]]))
    return A.astype(np.float32),B.astype(np.float32)

def train_adam(X,y,hidden,epochs=20,batch=512,lr=.001,seed=SEED):
    rng=np.random.default_rng(seed); dims=[X.shape[1],*hidden,1]
    W=[rng.normal(0,np.sqrt(2/dims[i]),(dims[i],dims[i+1])).astype(np.float32) for i in range(len(dims)-1)]
    b=[np.zeros((1,dims[i+1]),np.float32) for i in range(len(dims)-1)]; params=W+b
    m=[np.zeros_like(v) for v in params]; v=[np.zeros_like(v) for v in params]; t=0
    for _ in range(epochs):
        perm=rng.permutation(len(y))
        for start in range(0,len(y),batch):
            ix=perm[start:start+batch]; xb=X[ix]; yb=y[ix,None]
            acts=[xb]
            for i in range(len(hidden)): acts.append(np.maximum(acts[-1]@W[i]+b[i],0))
            z=acts[-1]@W[-1]+b[-1]; pred=sig(z); d=(pred-yb)/len(ix)
            gw=[None]*len(W); gb=[None]*len(b); gw[-1]=acts[-1].T@d+1e-4*W[-1]; gb[-1]=d.sum(0,keepdims=True)
            for i in range(len(W)-2,-1,-1):
                d=(d@W[i+1].T)*(acts[i+1]>0); gw[i]=acts[i].T@d+1e-4*W[i]; gb[i]=d.sum(0,keepdims=True)
            t+=1
            for j,g in enumerate(gw+gb):
                m[j]=.9*m[j]+.1*g; v[j]=.999*v[j]+.001*g*g
                params[j]-=lr*(m[j]/(1-.9**t))/(np.sqrt(v[j]/(1-.999**t))+1e-8)
    def pred_fn(Z):
        a=Z
        for i in range(len(hidden)): a=np.maximum(a@W[i]+b[i],0)
        return sig(a@W[-1]+b[-1]).ravel()
    return pred_fn

Xmiss,Xfull,y,pgen=make_data(); rng=np.random.default_rng(SEED); ix=rng.permutation(len(y)); cut=int(len(y)*.8); tr,te=ix[:cut],ix[cut:]
rows=[]
for arm,raw in [('complete_fields',np.column_stack([Xfull,np.zeros_like(Xfull)])),('optional_fields_missing',Xmiss)]:
    Xtr,Xte=prep(raw[tr],raw[te]); ytr,yte=y[tr],y[te]
    rows.append({'scenario':arm,'model':'constant_train_prevalence',**report(yte,np.full(len(yte),ytr.mean()))})
    for name,hidden,epochs in [('logistic_numpy',(),30),('mlp_128_64_32_16_numpy',(128,64,32,16),25)]:
        t=time.time(); f=train_adam(Xtr,ytr,hidden,epochs=epochs); fit=time.time()-t; t=time.time(); pp=f(Xte); pred=time.time()-t
        rows.append({'scenario':arm,'model':name,**report(yte,pp),'fit_seconds':round(fit,2),'predict_ms_per_10k':round(pred*1000/len(yte)*10000,2)})
# Save the optional-field scenario as the realistic toy input table.
X=Xmiss; yte=y[te]
np.savez('/tmp/approval_synthetic_dataset.npz',X=X,y=y,p_approval_generator=pgen,feature_names=np.array(FIELDS+['missing_'+f for f in FIELDS]))
with open('/tmp/approval_synthetic_dataset.csv','w',newline='') as f:
 w=csv.writer(f); w.writerow(FIELDS+['missing_'+c for c in FIELDS]+['approved']);
 for row,yy in zip(X,y): w.writerow([None if not np.isfinite(v) else float(v) for v in row]+[int(yy)])
out={'dataset':'synthetic SME application approvals; generated independently, not production/customer records','n':len(y),'train':len(tr),'test':len(te),'positive_rate_test':round(float(yte.mean()),4),'input_fields':FIELDS,'missingness':'optional business-plan fields masked independently; explicit missing flags; imputation/scaling fit on train only','target':'approved under documented demonstration policy; not default/arrears','metrics':rows,'limitation':'only NumPy logistic and 4-hidden-layer MLP run here; no real bank approval labels. A policy-generated synthetic label validates code, not real approval probabilities.'}
Path('/tmp/approval_synthetic_results.json').write_text(json.dumps(out,indent=2))
print(json.dumps(out,indent=2))
