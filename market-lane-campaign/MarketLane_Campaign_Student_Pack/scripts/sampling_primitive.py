#!/usr/bin/env python3
"""A reproducible Bernoulli primitive, NOT a customer-response model.

Students choose, calibrate and justify outcome probabilities from customer/message
context, then use a seeded sampler. No segmentation, allocation, winner selection,
response funnel or provider send is implemented here.
"""
import hashlib,random,argparse,json

def draw(seed,run_id,customer_id,event_key,probability):
    if not 0<=probability<=1:raise ValueError('Probability must be between 0 and 1.')
    key=f'{seed}|{run_id}|{customer_id}|{event_key}'.encode()
    derived=int.from_bytes(hashlib.sha256(key).digest()[:8],'big')
    return random.Random(derived).random()<probability

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--seed',type=int,default=73)
    a=p.parse_args();print(json.dumps({'mode':'SAMPLER_DEMO_ONLY','customer_id':'EXAMPLE','probability':.2,'sampled':draw(a.seed,'example','EXAMPLE','organic_purchase',.2),'note':'A sampled outcome is not a simulated causal model or a live response.'},indent=2))
