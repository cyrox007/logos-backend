import string, random
from hashlib import md5, sha1
import uuid

def csrf_generate(ip) -> dict:
    random_str: str = ''.join(random.choices(string.ascii_uppercase + string.digits, k = 10))
    iphash: str = random_str + ":" + md5(ip.encode() + random_str.encode()).hexdigest()
    requestToken: str = uuid.uuid4().hex
    sig: str = sha1(requestToken.encode() + ip.encode() + random_str.encode()).hexdigest()

    return {
        'ipHash': iphash,
        'requestToken': requestToken,
        'sig': sig
    }

def csrf_validate(sessionToken: str, formTokens: dict, ip: str) -> bool:
    if sessionToken is None or formTokens is None:
        return False
    
    if sessionToken != formTokens['requestToken']:
        return False
    
    ipHashSalt: str = formTokens['ipHash'].split(':')[0]
    if formTokens['ipHash'] != ipHashSalt + ":" + md5(ip.encode() + ipHashSalt.encode()).hexdigest():
        return False
    
    if formTokens['sig'] != sha1(sessionToken.encode() + ip.encode() + ipHashSalt.encode()).hexdigest():
        return False
    
    return True