import argparse, os, json, time, warnings
os.environ['OMP_NUM_THREADS']='4'; os.environ['OPENBLAS_NUM_THREADS']='4'; os.environ['MKL_NUM_THREADS']='4'
import numpy as np
import pandas as pd
import lightgbm as lgb

parser=argparse.ArgumentParser(description='SBA loan charge-off model benchmark')
parser.add_argument('--csv',required=True,help='SBA 7(a) FY2010-FY2019 FOIA CSV')
parser.add_argument('--results',default='/tmp/credit_model_results.json',help='JSON results output')
parser.add_argument('--train-sample',type=int,default=80000,help='stratified training sample size')
args=parser.parse_args()
PATH=args.csv
NUM=['GrossApproval','SBAGuaranteedApproval','TermInMonths','InitialInterestRate','JobsSupported']
CAT=['ProcessingMethod','FixedorVariableInterestInd','Naics2','BusinessType','BusinessAge','RevolverStatus','CollateralInd']
USE=['LoanStatus']+NUM+['ApprovalFY','ProcessingMethod','FixedorVariableInterestInd','NaicsCode','BusinessType','BusinessAge','RevolverStatus','CollateralInd']

def auc_ap(y, p):
    order=np.argsort(-p,kind='mergesort'); ys=y[order]; ps=p[order]; pos=int(y.sum()); neg=len(y)-pos
    ends=np.r_[np.flatnonzero(ps[1:] != ps[:-1]),len(y)-1]
    tp=np.cumsum(ys)[ends]; fp=(ends+1)-tp
    roc=float(np.trapezoid(np.r_[0,tp/pos,1],np.r_[0,fp/neg,1]))
    precision=tp/(ends+1); recall=tp/pos
    ap=float(np.sum(np.diff(np.r_[0,recall])*precision))
    return roc,ap

def sigmoid(z): return 1/(1+np.exp(-np.clip(z,-30,30)))

def metrics(y,p):
    p=np.clip(p,1e-7,1-1e-7); roc,ap=auc_ap(y,p)
    return {'roc_auc':round(roc,5),'pr_auc':round(ap,5),'brier':round(float(np.mean((p-y)**2)),6),'log_loss':round(float(-np.mean(y*np.log(p)+(1-y)*np.log(1-p))),6)}

def train_adam(X,y, hidden=(), epochs=15, batch_size=1024, seed=42, lr=.001, l2=.0001):
    rng=np.random.default_rng(seed); dims=[X.shape[1],*hidden,1]
    W=[rng.normal(0,np.sqrt(2/dims[i]),(dims[i],dims[i+1])) for i in range(len(dims)-1)]
    b=[np.zeros((1,dims[i+1])) for i in range(len(dims)-1)]
    params=[*W,*b]; m=[np.zeros_like(v) for v in params]; v=[np.zeros_like(v) for v in params]; step=0
    n=len(y)
    for epoch in range(epochs):
        perm=rng.permutation(n)
        for start in range(0,n,batch_size):
            ix=perm[start:start+batch_size]; xb=X[ix]; yb=y[ix,None]
            acts=[xb]
            for i in range(len(hidden)):
                acts.append(np.maximum(acts[-1]@W[i]+b[i],0))
            logits=acts[-1]@W[-1]+b[-1]; pred=sigmoid(logits)
            delta=(pred-yb)/len(ix); gW=[None]*len(W); gb=[None]*len(b)
            gW[-1]=acts[-1].T@delta+l2*W[-1]; gb[-1]=delta.sum(axis=0,keepdims=True)
            for i in range(len(W)-2,-1,-1):
                delta=(delta@W[i+1].T)*(acts[i+1]>0)
                gW[i]=acts[i].T@delta+l2*W[i]; gb[i]=delta.sum(axis=0,keepdims=True)
            grads=[*gW,*gb]; step+=1
            for j,g in enumerate(grads):
                m[j]=.9*m[j]+.1*g; v[j]=.999*v[j]+.001*(g*g)
                mh=m[j]/(1-.9**step); vh=v[j]/(1-.999**step)
                params[j]-=lr*mh/(np.sqrt(vh)+1e-8)
    def predict(Z):
        a=Z
        for i in range(len(hidden)): a=np.maximum(a@W[i]+b[i],0)
        return sigmoid(a@W[-1]+b[-1]).ravel()
    return predict

start=time.time()
df=pd.read_csv(PATH,usecols=USE,low_memory=False)
df['LoanStatus']=df['LoanStatus'].astype(str).str.strip().str.upper()
df['ApprovalFY']=pd.to_numeric(df['ApprovalFY'],errors='coerce')
df=df[df['LoanStatus'].isin(['P I F','CHGOFF']) & df['ApprovalFY'].between(2010,2015)].copy()
df['target']=(df['LoanStatus']=='CHGOFF').astype('int8')
df['Naics2']=df['NaicsCode'].astype('string').str.slice(0,2)
# only information plausibly known at approval/origination; exclude identity, status, charge-off dates/amounts and servicing outcomes
df=df.drop(columns=['LoanStatus','NaicsCode'])
train=df[df.ApprovalFY<=2014].copy(); test=df[df.ApprovalFY==2015].copy()
y_all=train.pop('target').to_numpy(dtype=np.float32); y_test=test.pop('target').to_numpy(dtype=np.float32)
train=train[NUM+['ApprovalFY']+CAT]; test=test[NUM+['ApprovalFY']+CAT]
# Deterministic 80k train sample, stratified to retain observed prevalence. Use full later-cohort test set.
rng=np.random.default_rng(42); take=[]
for cls in (0,1):
    cls_ix=np.flatnonzero(y_all==cls); n_take=round(args.train_sample*len(cls_ix)/len(y_all)); take.extend(rng.choice(cls_ix,size=min(n_take,len(cls_ix)),replace=False))
take=np.array(take); rng.shuffle(take)
train=train.iloc[take].reset_index(drop=True); y_train=y_all[take]
# numeric transforms fit only on training sample
for c in NUM+['ApprovalFY']:
    train[c]=pd.to_numeric(train[c],errors='coerce'); test[c]=pd.to_numeric(test[c],errors='coerce')
    if c in ['GrossApproval','SBAGuaranteedApproval','JobsSupported']:
        train[c]=np.log1p(train[c].clip(lower=0)); test[c]=np.log1p(test[c].clip(lower=0))
    med=float(train[c].median()); train[c]=train[c].fillna(med); test[c]=test[c].fillna(med)
    mu=float(train[c].mean()); sd=float(train[c].std()) or 1.0
    train[c]=(train[c]-mu)/sd; test[c]=(test[c]-mu)/sd
for c in CAT:
    train[c]=train[c].fillna('__MISSING__').astype(str).str.strip()
    test[c]=test[c].fillna('__MISSING__').astype(str).str.strip()
# Learn the category vocabulary on training years only; unseen test categories become all-zero columns.
X_train_df=pd.get_dummies(train,columns=CAT,dtype=np.float32)
X_test_df=pd.get_dummies(test,columns=CAT,dtype=np.float32).reindex(columns=X_train_df.columns,fill_value=0)
X_train=X_train_df.to_numpy(dtype=np.float32,copy=True); X_test=X_test_df.to_numpy(dtype=np.float32,copy=True)
X_train=np.nan_to_num(X_train); X_test=np.nan_to_num(X_test)
print('DATA',json.dumps({'dataset':'SBA 7(a) FOIA, FY2010-2019 file, extract 2026-06-30','rows_labeled':int(len(df)),'train_rows':int(len(train)),'test_rows':int(len(test)),'train_default_rate':round(float(y_train.mean()),5),'test_default_rate':round(float(y_test.mean()),5),'train_years':'2010-2014','test_year':2015,'features':int(X_train.shape[1]),'positive_definition':'LoanStatus CHGOFF; negative P I F','excluded_statuses':['CANCLD','EXEMPT','COMMIT']}),flush=True)
results=[]
def report(name,p,fit_s,pred_s):
    row={'model':name,**metrics(y_test,p),'fit_seconds':round(fit_s,2),'predict_ms_per_10k':round(pred_s*1000/len(y_test)*10000,2)}
    results.append(row); print('RESULT',json.dumps(row),flush=True)
# Linear logistic model, minibatch Adam, BCE with L2.
t=time.time(); pred_fn=train_adam(X_train,y_train,hidden=(),epochs=25,batch_size=2048,seed=42,lr=.01,l2=.001); fit_s=time.time()-t
t=time.time(); p=pred_fn(X_test); report('logistic_regression_numpy',p,fit_s,time.time()-t)
# Random forest: LightGBM random-forest mode with bagging and feature subsampling.
for name,params in [
 ('random_forest_lightgbm',{'boosting_type':'rf','objective':'binary','metric':'None','num_leaves':31,'max_depth':8,'learning_rate':1.0,'feature_fraction':.8,'bagging_fraction':.8,'bagging_freq':1,'min_data_in_leaf':80,'num_threads':4,'verbosity':-1,'seed':42,'feature_fraction_seed':42,'bagging_seed':42,'deterministic':True}),
 ('gradient_boosting_lightgbm',{'boosting_type':'gbdt','objective':'binary','metric':'None','num_leaves':31,'max_depth':-1,'learning_rate':.04,'feature_fraction':.9,'bagging_fraction':.9,'bagging_freq':1,'min_data_in_leaf':80,'lambda_l2':2.0,'num_threads':4,'verbosity':-1,'seed':42,'feature_fraction_seed':42,'bagging_seed':42,'deterministic':True})]:
    t=time.time(); d=lgb.Dataset(X_train,label=y_train,free_raw_data=True); model=lgb.train(params,d,num_boost_round=350); fit_s=time.time()-t
    t=time.time(); p=model.predict(X_test,num_threads=4); report(name,p,fit_s,time.time()-t)
# Small 64-32 fully connected neural net with ReLU and Adam.
t=time.time(); pred_fn=train_adam(X_train,y_train,hidden=(64,32),epochs=25,batch_size=2048,seed=42,lr=.001,l2=.001); fit_s=time.time()-t
t=time.time(); p=pred_fn(X_test); report('mlp_64_32_numpy',p,fit_s,time.time()-t)
result={'data':'U.S. SBA 7(a) FOIA FY2010-2019 as of 2026-06-30','target':'final status CHGOFF=1 vs P I F=0','split':'ApprovalFY 2010-2014 train / 2015 test','train_sample':len(train),'test_rows':len(test),'n_features':int(X_train.shape[1]),'metrics':results,'total_seconds':round(time.time()-start,2),'caveat':'Exploratory proxy benchmark, not Russian-company 90+ DPD validation; training sample is subset of resolved outcomes only, so survivorship/censoring and SBA-program selection bias apply.'}
with open(args.results,'w') as f: json.dump(result,f,indent=2)
print('SUMMARY',json.dumps(result),flush=True)
