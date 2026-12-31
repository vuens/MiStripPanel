//! 小米云直连：passToken → ssecurity/serviceToken → RC4 签名调用 miotspec。
//!
//! 算法与 micloud 的 miutils 逐字节一致（多一个字节都 401 / 解密失败）：
//! * nonce         = base64( i64 随机大端 8 字节 ‖ (毫秒/60000) 的最短大端字节 )
//! * signed_nonce  = base64( SHA256( b64decode(ssecurity) ‖ b64decode(nonce) ) )
//! * 数据加密      = RC4( b64decode(signed_nonce) )，先吞掉 1024 个 0 字节，再加密，base64
//! * 签名          = SHA1( "POST&/miotspec/...&k=v&...&signed_nonce" ) → base64

use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use rand::RngCore;
use serde_json::{json, Value};
use sha1::Sha1;
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::path::PathBuf;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

const LOGIN_URL: &str = "https://account.xiaomi.com/pass/serviceLogin";
const API_ROOT: &str = "https://api.io.mi.com/app";
const UA: &str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36";
const CACHE_TTL: u64 = 6 * 3600;

// ------------------------------------------------------------------ RC4

struct Rc4 {
    s: [u8; 256],
    i: u8,
    j: u8,
}

impl Rc4 {
    fn new(key: &[u8]) -> Self {
        let mut s = [0u8; 256];
        for (i, v) in s.iter_mut().enumerate() {
            *v = i as u8;
        }
        if !key.is_empty() {
            let mut j: u8 = 0;
            for i in 0..256 {
                j = j.wrapping_add(s[i]).wrapping_add(key[i % key.len()]);
                s.swap(i, j as usize);
            }
        }
        Self { s, i: 0, j: 0 }
    }

    fn apply(&mut self, data: &[u8]) -> Vec<u8> {
        let mut out = Vec::with_capacity(data.len());
        for &b in data {
            self.i = self.i.wrapping_add(1);
            self.j = self.j.wrapping_add(self.s[self.i as usize]);
            self.s.swap(self.i as usize, self.j as usize);
            let k = self.s[(self.s[self.i as usize].wrapping_add(self.s[self.j as usize])) as usize];
            out.push(b ^ k);
        }
        out
    }
}

fn rc4_transform(password_b64: &str, payload: &[u8]) -> Vec<u8> {
    let key = B64.decode(password_b64).unwrap_or_default();
    let mut r = Rc4::new(&key);
    let _ = r.apply(&[0u8; 1024]);
    r.apply(payload)
}

fn encrypt_rc4(password_b64: &str, payload: &str) -> String {
    B64.encode(rc4_transform(password_b64, payload.as_bytes()))
}

fn decrypt_rc4(password_b64: &str, payload_b64: &str) -> Result<String, String> {
    let raw = B64
        .decode(payload_b64.trim().as_bytes())
        .map_err(|e| format!("响应不是合法 base64：{e}"))?;
    let out = rc4_transform(password_b64, &raw);
    Ok(String::from_utf8_lossy(&out).to_string())
}

// ------------------------------------------------------------------ 算法

fn gen_nonce() -> String {
    let millis = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0);
    let mut rng = rand::thread_rng();
    let r: i64 = rng.next_u64() as i64;
    let mut buf = r.to_be_bytes().to_vec();
    let part2 = millis / 60000;
    let bits = 64 - part2.leading_zeros() as usize;
    let n = ((bits + 7) / 8).max(1);
    let be = part2.to_be_bytes();
    buf.extend_from_slice(&be[8 - n..]);
    B64.encode(buf)
}

fn signed_nonce(ssecurity: &str, nonce: &str) -> String {
    let mut h = Sha256::new();
    h.update(B64.decode(ssecurity.trim()).unwrap_or_default());
    h.update(B64.decode(nonce.trim()).unwrap_or_default());
    B64.encode(h.finalize())
}

fn enc_signature(url: &str, method: &str, signed_nonce: &str, params: &[(String, String)]) -> String {
    let path = url
        .split("com")
        .nth(1)
        .unwrap_or("")
        .replace("/app/", "/");
    let mut parts: Vec<String> = vec![method.to_uppercase(), path];
    for (k, v) in params {
        parts.push(format!("{k}={v}"));
    }
    parts.push(signed_nonce.to_string());
    let mut h = Sha1::new();
    h.update(parts.join("&").as_bytes());
    B64.encode(h.finalize())
}

fn enc_params(
    url: &str,
    method: &str,
    sn: &str,
    nonce: &str,
    data_json: &str,
    ssecurity: &str,
) -> Vec<(String, String)> {
    let mut params: Vec<(String, String)> = vec![("data".to_string(), data_json.to_string())];
    let sig0 = enc_signature(url, method, sn, &params);
    params.push(("rc4_hash__".to_string(), sig0));
    for p in params.iter_mut() {
        p.1 = encrypt_rc4(sn, &p.1);
    }
    let sig = enc_signature(url, method, sn, &params);
    params.push(("signature".to_string(), sig));
    params.push(("ssecurity".to_string(), ssecurity.to_string()));
    params.push(("_nonce".to_string(), nonce.to_string()));
    params
}

// ------------------------------------------------------------------ 客户端

pub struct MiCloud {
    pub user_id: String,
    pub pass_token: String,
    pub did: String,
    client: reqwest::Client,
    ssecurity: Option<String>,
    service_token: Option<String>,
    cache_path: PathBuf,
}

impl MiCloud {
    pub fn new(user_id: &str, pass_token: &str, did: &str, cache_path: PathBuf) -> Self {
        let client = reqwest::Client::builder()
            .user_agent(UA)
            .connect_timeout(Duration::from_secs(6))
            .timeout(Duration::from_secs(12))
            .build()
            .unwrap_or_else(|_| reqwest::Client::new());
        let mut me = Self {
            user_id: user_id.trim().to_string(),
            pass_token: pass_token.trim().to_string(),
            did: did.trim().to_string(),
            client,
            ssecurity: None,
            service_token: None,
            cache_path,
        };
        me.load_cache();
        me
    }

    fn load_cache(&mut self) {
        let Ok(text) = std::fs::read_to_string(&self.cache_path) else {
            return;
        };
        let Ok(v) = serde_json::from_str::<Value>(&text) else {
            return;
        };
        let same_user = v.get("user_id").and_then(|x| x.as_str()).map(|s| s == self.user_id).unwrap_or(false);
        let expire = v.get("expire").and_then(|x| x.as_f64()).unwrap_or(0.0);
        let now = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs_f64()).unwrap_or(0.0);
        if same_user && expire > now {
            if let (Some(ss), Some(st)) = (
                v.get("ssecurity").and_then(|x| x.as_str()),
                v.get("service_token").and_then(|x| x.as_str()),
            ) {
                if !ss.is_empty() && !st.is_empty() {
                    self.ssecurity = Some(ss.to_string());
                    self.service_token = Some(st.to_string());
                }
            }
        }
    }

    fn save_cache(&self) {
        let expire = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_secs_f64())
            .unwrap_or(0.0)
            + CACHE_TTL as f64;
        let body = json!({
            "user_id": self.user_id,
            "ssecurity": self.ssecurity.clone().unwrap_or_default(),
            "service_token": self.service_token.clone().unwrap_or_default(),
            "expire": expire,
        });
        if let Ok(text) = serde_json::to_string_pretty(&body) {
            let _ = std::fs::write(&self.cache_path, text);
        }
    }

    pub fn invalidate(&mut self) {
        self.ssecurity = None;
        self.service_token = None;
        let _ = std::fs::remove_file(&self.cache_path);
    }

    fn account_cookie(&self) -> String {
        format!("passToken={}; userId={}", self.pass_token, self.user_id)
    }

    /// passToken 换一对新的 ssecurity / serviceToken。
    pub async fn relogin(&mut self) -> Result<(), String> {
        if self.pass_token.is_empty() || self.user_id.is_empty() {
            return Err("还没填账号 ID / 通行证".into());
        }
        let resp = self
            .client
            .get(LOGIN_URL)
            .query(&[("_json", "true"), ("sid", "xiaomiio"), ("_locale", "zh_CN")])
            .header("Cookie", self.account_cookie())
            .send()
            .await
            .map_err(|e| format!("登录请求失败：{}", short_err(&e)))?;

        if resp.status().as_u16() == 403 {
            return Err("账号服务拒绝了请求（403）".into());
        }
        let text = resp.text().await.map_err(|e| format!("读登录响应失败：{}", short_err(&e)))?;
        let body = text.split("&&&START&&&").last().unwrap_or("").trim();
        let data: Value = serde_json::from_str(body)
            .map_err(|_| format!("登录响应无法解析：{}", head(body, 120)))?;

        let code = data.get("code").and_then(|v| v.as_i64()).unwrap_or(-1);
        let ssecurity = data.get("ssecurity").and_then(|v| v.as_str()).unwrap_or("").to_string();
        if code != 0 || ssecurity.is_empty() {
            return Err(format!("通行证失效（code={code}），请重新从浏览器复制 passToken"));
        }
        let location = data.get("location").and_then(|v| v.as_str()).unwrap_or("").to_string();
        if location.is_empty() {
            return Err("登录响应里没有 location，无法换取 serviceToken".into());
        }

        let resp2 = self
            .client
            .get(&location)
            .header("Cookie", self.account_cookie())
            .send()
            .await
            .map_err(|e| format!("换 serviceToken 失败：{}", short_err(&e)))?;

        let mut token = String::new();
        for h in resp2.headers().get_all("set-cookie").iter() {
            let Ok(s) = h.to_str() else { continue };
            for part in s.split(';') {
                let t = part.trim();
                if let Some(rest) = t.strip_prefix("serviceToken=") {
                    if !rest.is_empty() {
                        token = rest.to_string();
                    }
                }
            }
        }
        if token.is_empty() {
            return Err("sts 没有返回 serviceToken（通行证可能已过期）".into());
        }

        self.ssecurity = Some(ssecurity);
        self.service_token = Some(token);
        self.save_cache();
        Ok(())
    }

    async fn ensure_login(&mut self) -> Result<(), String> {
        if self.ssecurity.is_none() || self.service_token.is_none() {
            self.relogin().await?;
        }
        Ok(())
    }

    async fn post(&self, path: &str, data_text: &str) -> Result<String, String> {
        let ssecurity = self.ssecurity.clone().ok_or("没登录")?;
        let service_token = self.service_token.clone().ok_or("没登录")?;
        let url = format!("{API_ROOT}{path}");
        let nonce = gen_nonce();
        let sn = signed_nonce(&ssecurity, &nonce);
        let params = enc_params(&url, "POST", &sn, &nonce, data_text, &ssecurity);

        let cookies = format!(
            "userId={}; serviceToken={}; yetAnotherServiceToken={}; locale=zh_CN; timezone=GMT+08:00; is_daylight=0; dst_offset=0; channel=MI_APP_STORE",
            self.user_id, service_token, service_token
        );

        let resp = self
            .client
            .post(&url)
            .header("Cookie", cookies)
            .header("Accept-Encoding", "identity")
            .header("x-xiaomi-protocal-flag-cli", "PROTOCAL-HTTP2")
            .header("MIOT-ENCRYPT-ALGORITHM", "ENCRYPT-RC4")
            .form(&params)
            .send()
            .await
            .map_err(|e| format!("请求失败：{}", short_err(&e)))?;

        let status = resp.status().as_u16();
        if status == 403 {
            return Err("云端拒绝了这次请求（403）".into());
        }
        if status != 200 {
            return Err(format!("云端返回 HTTP {status}"));
        }
        let text = resp.text().await.map_err(|e| format!("读响应失败：{}", short_err(&e)))?;
        decrypt_rc4(&sn, &text)
    }

    async fn call(&mut self, path: &str, payload: &Value, raw: bool) -> Result<Value, String> {
        self.ensure_login().await?;
        let data_text = if raw {
            payload.as_str().map(|s| s.to_string()).unwrap_or_else(|| payload.to_string())
        } else {
            payload.to_string()
        };

        let mut attempt = 0;
        loop {
            attempt += 1;
            let resp = self.post(path, &data_text).await?;
            if resp.trim().is_empty() {
                if attempt == 1 {
                    self.relogin().await?;
                    continue;
                }
                return Err("云端无响应".into());
            }
            let data: Value = serde_json::from_str(&resp)
                .map_err(|_| format!("响应不是 JSON：{}", head(&resp, 120)))?;
            let code = data.get("code").and_then(|v| v.as_i64()).unwrap_or(-1);
            if code == 0 {
                return Ok(data);
            }
            if attempt == 1 && (code == 2 || code == 3 || code == 401) {
                self.relogin().await?;
                continue;
            }
            let msg = data.get("message").and_then(|v| v.as_str()).unwrap_or("未知错误");
            return Err(format!("{msg} (code={code})"));
        }
    }

    /// 读若干路的 power（piid=1），返回 {siid: 开/关}。
    pub async fn get_props(&mut self, siids: &[i64]) -> Result<HashMap<i64, bool>, String> {
        if siids.is_empty() {
            return Ok(HashMap::new());
        }
        let params: Vec<Value> = siids
            .iter()
            .map(|s| json!({ "did": self.did, "siid": s, "piid": 1 }))
            .collect();
        let payload = json!({ "datasource": 2, "params": params });
        let data = self.call("/miotspec/prop/get", &payload, false).await?;
        let mut out = HashMap::new();
        if let Some(list) = data.get("result").and_then(|v| v.as_array()) {
            for item in list {
                let code = item.get("code").and_then(|v| v.as_i64()).unwrap_or(-1);
                if code != 0 {
                    continue;
                }
                if let (Some(siid), Some(v)) = (
                    item.get("siid").and_then(|v| v.as_i64()),
                    item.get("value").and_then(|v| v.as_bool()),
                ) {
                    out.insert(siid, v);
                }
            }
        }
        Ok(out)
    }

    /// 数这台设备到底有几路开关：逐个 siid 读 piid 1，值是真布尔才算一路。
    pub async fn probe_channels(&mut self, limit: i64) -> Result<Vec<i64>, String> {
        let limit = limit.max(1);
        let siids: Vec<i64> = (1..=limit).collect();
        let params: Vec<Value> = siids
            .iter()
            .map(|s| json!({ "did": self.did, "siid": s, "piid": 1 }))
            .collect();
        let payload = json!({ "datasource": 2, "params": params });
        let data = self.call("/miotspec/prop/get", &payload, false).await?;
        let mut found = Vec::new();
        if let Some(list) = data.get("result").and_then(|v| v.as_array()) {
            for item in list {
                let code = item.get("code").and_then(|v| v.as_i64()).unwrap_or(-1);
                if code != 0 {
                    continue;
                }
                if item.get("value").map(|v| v.is_boolean()).unwrap_or(false) {
                    if let Some(siid) = item.get("siid").and_then(|v| v.as_i64()) {
                        found.push(siid);
                    }
                }
            }
        }
        found.sort_unstable();
        found.dedup();
        Ok(found)
    }

    pub async fn set_prop(&mut self, siid: i64, on: bool) -> Result<(), String> {
        let payload = json!({ "params": [{ "did": self.did, "siid": siid, "piid": 1, "value": on }] });
        let data = self.call("/miotspec/prop/set", &payload, false).await?;
        if let Some(list) = data.get("result").and_then(|v| v.as_array()) {
            for item in list {
                let code = item.get("code").and_then(|v| v.as_i64()).unwrap_or(0);
                if item.get("siid").and_then(|v| v.as_i64()) == Some(siid) && code != 0 {
                    return Err(format!("第 {siid} 路设置失败 code={code}"));
                }
            }
        }
        Ok(())
    }

    async fn device_list_raw(&mut self) -> Result<Vec<Value>, String> {
        let payload = json!({ "getVirtualModel": false, "getHuamiDevices": 1 });
        let data = self
            .call("/home/device_list", &Value::String(payload.to_string()), true)
            .await?;
        let mut result = data.get("result").cloned().unwrap_or(Value::Array(vec![]));
        if result.is_object() {
            result = result.get("list").cloned().unwrap_or(Value::Array(vec![]));
        }
        Ok(result.as_array().cloned().unwrap_or_default())
    }

    /// 设备清单：填「设备号」时让人从列表里挑。
    pub async fn device_list(&mut self) -> Result<Vec<Value>, String> {
        let list = self.device_list_raw().await?;
        let mut out = Vec::new();
        for item in list {
            let did = item.get("did").map(|v| v.as_str().map(|s| s.to_string()).unwrap_or_else(|| v.to_string()));
            let Some(did) = did.filter(|d| !d.is_empty()) else { continue };
            out.push(json!({
                "did": did,
                "name": item.get("name").and_then(|v| v.as_str()).unwrap_or(""),
                "model": item.get("model").and_then(|v| v.as_str()).unwrap_or(""),
                "online": item.get("isOnline").and_then(|v| v.as_bool()).unwrap_or(false),
            }));
        }
        Ok(out)
    }

    pub async fn device_online(&mut self) -> Result<bool, String> {
        let list = self.device_list_raw().await?;
        for item in list {
            let did = item.get("did").map(|v| v.as_str().map(|s| s.to_string()).unwrap_or_else(|| v.to_string()));
            if did.as_deref() == Some(self.did.as_str()) {
                return Ok(item.get("isOnline").and_then(|v| v.as_bool()).unwrap_or(false));
            }
        }
        Ok(false)
    }
}

fn head(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

/// reqwest 的错误 Debug 太长，界面只想知道是超时还是连不上。
fn short_err(e: &reqwest::Error) -> String {
    if e.is_timeout() {
        "超时".to_string()
    } else if e.is_connect() {
        "连不上".to_string()
    } else if e.is_decode() {
        "解码失败".to_string()
    } else {
        e.to_string().chars().take(80).collect()
    }
}
