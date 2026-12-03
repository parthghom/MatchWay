from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
import random
import pytest
from app.engine.lru_cache import LRUCache

@pytest.mark.parametrize('capacity', [0,-1,True,1.5,None,'2'])
def test_bad_capacity(capacity):
    with pytest.raises(ValueError): LRUCache(capacity)

@pytest.mark.parametrize('key', [True,None,1.5,[],{}])
def test_bad_key(key):
    c=LRUCache(2)
    with pytest.raises(TypeError): c.put(key,1)
    assert c.get(key,'missing')=='missing'
    assert not c.remove(key) and not c.contains(key)

def test_order_update_eviction():
    c=LRUCache(2)
    assert c.put('a',1) is None
    c.put('b',2)
    assert c.contains('a') and c.keys()==['b','a']
    assert c.get('a')==1 and c.keys()==['a','b']
    assert c.put('a',3) is None and len(c)==2
    assert c.put('c',4)==('b',2)
    assert c.get('b') is None and c.keys()==['c','a']
    assert c.remove('a') and not c.remove('a')
    c.clear(); assert c.keys()==[] and c.size()==0

def test_capacity_one_and_none():
    c=LRUCache(1); c.put(1,None)
    assert c.contains(1) and c.get(1,'missing') is None
    assert c.put('1',2)==(1,None)

def test_randomized_reference():
    rng=random.Random(42); c=LRUCache(17); ref=OrderedDict()
    for _ in range(3000):
        k=rng.randrange(40); op=rng.randrange(4)
        if op==0:
            v=rng.randrange(100); ref[k]=v; ref.move_to_end(k)
            expected=ref.popitem(last=False) if len(ref)>17 else None
            assert c.put(k,v)==expected
        elif op==1:
            assert c.get(k)==ref.get(k)
            if k in ref: ref.move_to_end(k)
        elif op==2:
            assert c.remove(k)==(k in ref); ref.pop(k,None)
        else: assert c.contains(k)==(k in ref)
        assert c.keys()==list(reversed(ref)) and len(c)==len(ref)

def test_concurrent_operations():
    c=LRUCache(128)
    def worker(i):
        for j in range(40):
            k=i*100+j; c.put(k,j); assert c.get(k)==j; assert c.remove(k)
        c.put(i,i)
    with ThreadPoolExecutor(max_workers=8) as pool:
        for f in [pool.submit(worker,i) for i in range(8)]: f.result(timeout=5)
    assert set(c.keys())==set(range(8)) and len(c)==8
