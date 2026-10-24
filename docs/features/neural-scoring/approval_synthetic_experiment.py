"""Synthetic dual-output SME application model benchmark; research only."""
import csv,json,time
from pathlib import Path
import numpy as np

SEED=42; N=20000
FIELDS=['business_age_months','monthly_revenue','monthly_cost_share','monthly_debt_share','active_loan_count','delinquencies_12m','bureau_score','tax_debt','loan_to_revenue','founder_contribution_share','cash_reserve_months','demand_evidence','signed_order_coverage','gross_margin','breakeven_months','stress_runway_months','stress_response_code','import_cost_share','market_growth','base_interest_rate','business_is_new']
RULE_FIELDS=['startup_budget','founder_capital','planned_monthly_sales','capacity_monthly_sales','largest_customer_share','largest_supplier_share','import_cost_mitigation','critical_data_status']
OPTIONAL=['business_age_months','bureau_score','founder_contribution_share','cash_reserve_months','demand_evidence','signed_order_coverage','gross_margin','breakeven_months','stress_runway_months','stress_response_code','import_cost_share']
def sig(x):return 1/(1+np.exp(-np.clip(x,-30,30)))
def make_data(n=N,seed=SEED):
 r=np.random.default_rng(seed); new=r.binomial(1,.28,n)
 age=np.where(new==1,0,r.gamma(5,13,n).clip(1,240)); rev=np.exp(r.normal(np.log(550000),.9,n)).clip(25000,15000000)
 cost=r.beta(6,3,n)*1.25; debt=r.beta(1.5,9,n)*.9; loans=r.poisson(.75,n).clip(0,5)
 delinq=r.poisson(.22,n).clip(0,5); bureau=(r.normal(670,80,n)-delinq*28).clip(300,900); tax=r.binomial(1,.09,n)
 loanratio=np.exp(r.normal(-1,.8,n)).clip(.05,8); equity=r.beta(2,5,n); reserve=np.exp(r.normal(np.log(3),.8,n)).clip(.1,24)
 demand=r.choice([0,1,2,3],n,p=[.18,.27,.28,.27]); orders=r.beta(2,5,n); margin=r.beta(4,5,n); break_even=np.exp(r.normal(np.log(8),.65,n)).clip(1,36)
 action=r.choice([0,1,2,3,4,5],n,p=[.17,.18,.15,.14,.16,.20]); action_effect=np.array([0,.08,.07,.06,.05,.13])[action]
 stress_runway=((reserve*rev*.22)+(rev*action_effect))/np.maximum(rev*(cost+.30*.55-1+debt),rev*.04); stress_runway=stress_runway.clip(.1,24)
 imp=r.beta(2,6,n); growth=r.normal(.025,.10,n).clip(-.35,.35); rate=r.normal(.055,.018,n).clip(.005,.14)
 # Separate synthetic outcome mechanisms: approval decision and full repayment among an issued loan.
 p_repaid=sig(1.35-2.2*debt-.40*loans-.95*delinq-.62*tax-.70*loanratio/2.5+1.05*equity+.10*reserve+.38*(demand>=2)+.55*orders+.60*margin-.04*break_even+.32*(stress_runway>=6)-1.2*imp*rate/.055+.20*(age>24)-.2*new+r.normal(0,.35,n))
 block=(loans>=2)&((new==1)|(rev<300000)) # illustrative candidate policy: no automatic approval for 3rd loan in a small/new business
 p_approved=sig(.20-2.4*debt-.45*loans-1.1*delinq-.95*tax-1.15*loanratio/2.5+1.65*equity+.12*reserve+.48*(demand>=2)+.48*(demand==3)+.80*orders+.75*margin-.045*break_even+.30*(stress_runway>=6)+.24*(action>=5)+.40*growth-1.5*imp*rate/.055+.20*(age>24)-.18*new+r.normal(0,.5,n))
 p_approved=np.where(block,0.0,p_approved)
 y_approved=r.binomial(1,p_approved).astype(np.float32); y_repaid=r.binomial(1,p_repaid).astype(np.float32)
 x=np.column_stack([age,rev,cost,debt,loans,delinq,bureau,tax,loanratio,equity,reserve,demand,orders,margin,break_even,stress_runway,action,imp,growth,rate,new]).astype(np.float32); full=x.copy(); miss=np.zeros_like(x)
 # Auxiliary inputs are consumed by deterministic red-flag rules, not the learned probability model.
 rule_rng=np.random.default_rng(seed+1)
 budget=np.exp(rule_rng.normal(np.log(2500000),.8,n)).clip(200000,30000000)
 founder_capital=budget*equity
 planned_sales=rev*np.exp(rule_rng.normal(.05,.45,n)).clip(.25,3.0)
 capacity_sales=rev*np.exp(rule_rng.normal(.05,.40,n)).clip(.25,3.0)
 inconsistent=rule_rng.random(n)<.08
 planned_sales[inconsistent]=capacity_sales[inconsistent]*rule_rng.uniform(1.25,2.0,inconsistent.sum())
 largest_customer=rule_rng.beta(2,5,n).clip(0,1); largest_supplier=rule_rng.beta(2,4,n).clip(0,1)
 import_mitigation=rule_rng.binomial(1,.55,n)
 # 0=current/verified, 1=user-declared only, 2=stale, 3=source unavailable, 4=no credit history, 5=required field missing.
 data_status=rule_rng.choice([0,1,2,3,4,5],n,p=[.54,.20,.08,.08,.06,.04])
 rule_data=np.column_stack([budget,founder_capital,planned_sales,capacity_sales,largest_customer,largest_supplier,import_mitigation,data_status]).astype(np.float32)
 for name in OPTIONAL:
  j=FIELDS.index(name); m=r.random(n)<(.30 if name in ['founder_contribution_share','cash_reserve_months','stress_runway_months','stress_response_code'] else .16); x[m,j]=np.nan; miss[m,j]=1
 X=np.column_stack([x,miss]).astype(np.float32); Xfull=np.column_stack([full,np.zeros_like(full)]).astype(np.float32)
 return X,Xfull,y_approved,y_repaid,p_approved,p_repaid,block,rule_data

def prep(Xtr,Xte):
 med=np.nanmedian(Xtr[:,:len(FIELDS)],0); med=np.nan_to_num(med); a=np.where(np.isnan(Xtr[:,:len(FIELDS)]),med,Xtr[:,:len(FIELDS)]); b=np.where(np.isnan(Xte[:,:len(FIELDS)]),med,Xte[:,:len(FIELDS)])
 mu=a.mean(0); sd=a.std(0); sd[sd<1e-6]=1; return np.nan_to_num(np.column_stack([(a-mu)/sd,Xtr[:,len(FIELDS):]])).astype(np.float32),np.nan_to_num(np.column_stack([(b-mu)/sd,Xte[:,len(FIELDS):]])).astype(np.float32)
def auc_ap(y,p):
 order=np.argsort(-p,kind='mergesort'); yy=y[order]; pp=p[order]; pos=float(y.sum()); neg=len(y)-pos; ends=np.r_[np.flatnonzero(pp[1:]!=pp[:-1]),len(y)-1]; tp=np.cumsum(yy)[ends]; fp=(ends+1)-tp
 return float(np.trapezoid(np.r_[0,tp/pos,1],np.r_[0,fp/neg,1])),float(np.sum(np.diff(np.r_[0,tp/pos])*(tp/(ends+1))))
def metrics(y,p):
 p=np.clip(p,1e-7,1-1e-7); auc,ap=auc_ap(y,p); return {'roc_auc':round(auc,4),'pr_auc':round(ap,4),'brier':round(float(np.mean((p-y)**2)),5),'log_loss':round(float(-np.mean(y*np.log(p)+(1-y)*np.log(1-p))),5)}
def train_adam(X,y,hidden=(),epochs=25,batch=512,seed=SEED):
 rng=np.random.default_rng(seed); dims=[X.shape[1],*hidden,1]; W=[rng.normal(0,np.sqrt(2/dims[i]),(dims[i],dims[i+1])).astype(np.float32) for i in range(len(dims)-1)]; b=[np.zeros((1,dims[i+1]),np.float32) for i in range(len(dims)-1)]; par=W+b; m=[np.zeros_like(q) for q in par]; v=[np.zeros_like(q) for q in par]; step=0
 for _ in range(epochs):
  perm=rng.permutation(len(y))
  for start in range(0,len(y),batch):
   ix=perm[start:start+batch]; xb=X[ix]; yb=y[ix,None]; acts=[xb]
   for i in range(len(hidden)):acts.append(np.maximum(acts[-1]@W[i]+b[i],0))
   d=(sig(acts[-1]@W[-1]+b[-1])-yb)/len(ix); gw=[None]*len(W); gb=[None]*len(b); gw[-1]=acts[-1].T@d+1e-4*W[-1]; gb[-1]=d.sum(0,keepdims=True)
   for i in range(len(W)-2,-1,-1):d=(d@W[i+1].T)*(acts[i+1]>0);gw[i]=acts[i].T@d+1e-4*W[i];gb[i]=d.sum(0,keepdims=True)
   step+=1
   for j,g in enumerate(gw+gb):m[j]=.9*m[j]+.1*g;v[j]=.999*v[j]+.001*g*g;par[j]-=.001*(m[j]/(1-.9**step))/(np.sqrt(v[j]/(1-.999**step))+1e-8)
 def pred(z):
  a=z
  for i in range(len(hidden)):a=np.maximum(a@W[i]+b[i],0)
  return sig(a@W[-1]+b[-1]).ravel()
 return pred

def red_flags(row,rule_row=None):
 d=dict(zip(FIELDS,row[:len(FIELDS)])); a=dict(zip(RULE_FIELDS,rule_row)) if rule_row is not None else {}; flags=[]; block=False
 def add(code,message,observed,threshold,source,status='needs_review'):
  flags.append({'code':code,'message':message,'observed':observed,'threshold':threshold,'source':source,'status':status})
 n=int(d['active_loan_count']) if np.isfinite(d['active_loan_count']) else None
 if n is not None and n>=2 and (d['business_is_new']==1 or d['monthly_revenue']<300000):
  add('candidate_policy_block_third_loan_small_or_new','2+ действующих кредита у нового или малодоходного бизнеса',n,'не менее 2; выручка < 300 000 ₽ или новый бизнес','БКИ + заявление','candidate_policy_block'); block=True
 if np.isfinite(d['monthly_debt_share']) and d['monthly_debt_share']>=.50:
  add('monthly_debt_load_ge_50pct_revenue','Платежи по долгам занимают не менее 50% выручки',round(float(d['monthly_debt_share']*100),1),'≥ 50% выручки','БКИ + финансовая анкета')
 if np.isfinite(d['delinquencies_12m']) and d['delinquencies_12m']>=2:
  add('two_or_more_recent_delinquencies','Две или более просрочки за последние 12 месяцев',int(d['delinquencies_12m']),'≥ 2 за 12 месяцев','БКИ')
 if d['tax_debt']==1:add('tax_debt_reported','Заявлена непогашенная налоговая задолженность',True,'задолженность есть','реестр/документы','verify_source')
 if np.isfinite(d['stress_runway_months']) and d['stress_runway_months']<3:
  add('stress_reserve_under_3_months','При падении продаж на 30% резерва хватит менее чем на 3 месяца',round(float(d['stress_runway_months']),1),'< 3 месяцев','стресс-расчёт анкеты')
 if d['business_is_new']==1 and (not np.isfinite(d['demand_evidence']) or d['demand_evidence']<2):
  add('new_business_demand_not_confirmed','У нового бизнеса спрос не подтверждён договорами или оплаченными заказами',None if not np.isfinite(d['demand_evidence']) else int(d['demand_evidence']),'>= 2: письма/договоры/заказы','анкета/документы')
 if a:
  if np.isfinite(a['planned_monthly_sales']) and np.isfinite(a['capacity_monthly_sales']) and a['planned_monthly_sales']>1.2*max(a['capacity_monthly_sales'],1):
   add('sales_plan_exceeds_capacity','План продаж выше расчётной мощности более чем на 20%',round(float(a['planned_monthly_sales']),0),f"≤ {a['capacity_monthly_sales']*1.2:,.0f} ₽/мес.",'план продаж + расчёт мощности')
  if a['largest_customer_share']>=.50:
   add('customer_concentration','На крупнейшего клиента приходится не менее половины выручки',round(float(a['largest_customer_share']*100),1),'≥ 50%','анкета/управленческий учёт')
  if a['largest_supplier_share']>=.60:
   add('supplier_concentration','На одного поставщика приходится не менее 60% закупок',round(float(a['largest_supplier_share']*100),1),'≥ 60%','анкета/договоры')
  if d['import_cost_share']>=.40 and a['import_cost_mitigation']==0:
   add('unmitigated_import_exposure','Высокая доля импортных затрат без плана компенсации роста курса',round(float(d['import_cost_share']*100),1),'≥ 40% и нет плана','анкета/план закупок')
  if d['business_is_new']==1 and a['startup_budget']>0 and a['founder_capital']/a['startup_budget']<.15:
   add('low_startup_capital','Собственный капитал меньше 15% бюджета запуска',round(float(a['founder_capital']/a['startup_budget']*100),1),'< 15%','бюджет запуска + подтверждение средств')
  ds=int(a['critical_data_status'])
  if ds==1:add('critical_data_unverified','Критичные сведения указаны пользователем, но не подтверждены',ds,'нужна проверка источника','статус источника','verify_source')
  elif ds==2:add('critical_data_stale','Критичные сведения устарели',ds,'нужны актуальные данные','дата обновления','refresh_data')
  elif ds==3:add('critical_source_unavailable','Критичный источник временно недоступен; оценку нужно перепроверить',ds,'повторить запрос','статус источника','source_unavailable')
  elif ds==5:add('critical_data_missing','Не хватает обязательного критичного сведения для надёжной оценки',ds,'нужно запросить поле','анкета','request_data')
  # Status 4 (no credit history) is deliberately informational, not a negative flag.
 return flags,block

def main():
 try: import lightgbm as lgb
 except Exception as e: raise SystemExit(f'LightGBM runtime unavailable: {e}')
 X,Xfull,ya,yr,pa,pr,block,rule_data=make_data(); rng=np.random.default_rng(SEED); ix=rng.permutation(len(ya)); cut=int(.8*len(ix)); tr,te=ix[:cut],ix[cut:]; results=[]; lgb_test_predictions={}
 for arm,raw in [('complete',Xfull),('optional_missing',X)]:
  # LightGBM native NaN handling; dense numeric input. We also use training-only imputation for NumPy baselines.
  Xt,Xv=raw[tr],raw[te]
  for target_name,y in [('approved',ya),('repaid',yr)]:
   ytr,yte=y[tr],y[te]
   params={'objective':'binary','metric':'None','learning_rate':.04,'num_leaves':31,'max_depth':-1,'min_data_in_leaf':80,'feature_fraction':.9,'bagging_fraction':.9,'bagging_freq':1,'lambda_l2':2,'num_threads':4,'verbosity':-1,'seed':SEED,'feature_fraction_seed':SEED,'bagging_seed':SEED,'deterministic':True,'force_col_wise':True}
   t=time.time(); model=lgb.train(params,lgb.Dataset(Xt,label=ytr),num_boost_round=250); fit=time.time()-t; pred=model.predict(Xv); lgb_test_predictions[(arm,target_name)]=pred; row={'scenario':arm,'target':target_name,'model':'LightGBM_GBDT',**metrics(yte,pred),'fit_seconds':round(fit,2)};results.append(row)
   if target_name=='approved':
    adjusted=pred.copy(); nflags=0
    for k,idx in enumerate(te):
     flags,hard=red_flags(X[idx],rule_data[idx]);nflags+=bool(flags)
     if hard:adjusted[k]=0.0
    row2={'scenario':arm,'target':'approved','model':'LightGBM_plus_rule_override','rule_flagged_test_rows':int(nflags),'hard_override_rows':int(block[te].sum()),**metrics(yte,np.clip(adjusted,1e-7,1-1e-7))};results.append(row2)
  # Neural comparisons for both outputs on same split/features
  A,B=prep(Xt,Xv)
  for target_name,y in [('approved',ya),('repaid',yr)]:
   t=time.time(); f=train_adam(A,y[tr],(128,64,32,16)); fit=time.time()-t; pred=f(B);results.append({'scenario':arm,'target':target_name,'model':'MLP_128_64_32_16',**metrics(y[te],pred),'fit_seconds':round(fit,2)})
   if target_name=='approved':
    adjusted=pred.copy();
    for k,idx in enumerate(te):
     _,hard=red_flags(X[idx],rule_data[idx]);
     if hard:adjusted[k]=0.0
    results.append({'scenario':arm,'target':'approved','model':'MLP_plus_rule_override','hard_override_rows':int(block[te].sum()),**metrics(y[te],np.clip(adjusted,1e-7,1-1e-7))})
 flag_counts={}
 flag_examples={}
 for test_pos,idx in enumerate(te):
  flags,_=red_flags(X[idx],rule_data[idx])
  for f in flags:flag_counts[f['code']]=flag_counts.get(f['code'],0)+1
  if flags and len(flag_examples)<20:flag_examples[int(idx)]={'flags':flags,'lightgbm_approval_probability_optional_missing':float(lgb_test_predictions[('optional_missing','approved')][test_pos]),'lightgbm_repayment_probability_optional_missing':float(lgb_test_predictions[('optional_missing','repaid')][test_pos])}
 out={'dataset':'synthetic only; independent application rows; seed 42','rows':len(ya),'train_rows':len(tr),'test_rows':len(te),'approval_prevalence_test':round(float(ya[te].mean()),4),'repayment_prevalence_test':round(float(yr[te].mean()),4),'targets':{'approved':'decision under simulated policy, including candidate rule block','repaid':'simulated full repayment among hypothetical issued loans; no real outcomes'},'optional_missingness':'independent 16-30% masks plus explicit missing indicators; LightGBM native missing handling; MLP train-only imputation/scaling','candidate_rule':'2+ existing loans and (new business OR monthly revenue < 300000) => candidate policy hard block of automatic approval; illustrative only','red_flag_counts_in_test':flag_counts,'red_flag_examples':flag_examples,'metrics':results,'limitations':'No real approval or repayment labels. Synthetic policy is not a lender policy. Rule thresholds are unvalidated. Human decides. LightGBM tree output and rule-adjusted output are shown separately.'}
 Path('/tmp/dual_model_results.json').write_text(json.dumps(out,indent=2));
 with open('/tmp/dual_model_dataset.csv','w',newline='') as f:
  w=csv.writer(f);w.writerow(FIELDS+['missing_'+x for x in FIELDS]+RULE_FIELDS+['approved','repaid']);
  for row,aux,a,b in zip(X,rule_data,ya,yr):w.writerow([None if not np.isfinite(v) else float(v) for v in row]+[float(v) for v in aux]+[int(a),int(b)])
 print(json.dumps(out,indent=2))
if __name__=='__main__':main()
