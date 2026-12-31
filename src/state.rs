//! 运行态：配置、各路开关值、云端健康、轮询。

use crate::cloud::MiCloud;
use crate::config::{self, Config};
use std::collections::HashMap;
use std::sync::Mutex;
use std::time::Instant;

#[derive(Debug, Clone, Default)]
pub struct Health {
    pub online: bool,
    pub error: Option<String>,
    pub last_ok: Option<Instant>,
    pub device_online: bool,
}

pub struct AppState {
    pub cfg: Mutex<Config>,
    pub values: Mutex<HashMap<i64, bool>>,
    pub health: Mutex<Health>,
    /// (凭据指纹, 客户端)：凭据一改就重建，避免拿着旧 token 一直报错。
    cloud: tokio::sync::Mutex<Option<(String, MiCloud)>>,
}

impl AppState {
    pub fn load() -> Self {
        let cfg = config::load();
        Self {
            cfg: Mutex::new(cfg),
            values: Mutex::new(HashMap::new()),
            health: Mutex::new(Health::default()),
            cloud: tokio::sync::Mutex::new(None),
        }
    }

    pub fn cfg_snapshot(&self) -> Config {
        self.cfg.lock().map(|c| c.clone()).unwrap_or_default()
    }

    pub fn save_cfg(&self) -> Result<(), String> {
        let cfg = self.cfg.lock().map(|c| c.clone()).map_err(|_| "配置被占用".to_string())?;
        config::save(&cfg).map_err(|e| format!("保存配置失败：{e}"))
    }

    /// 设置窗整体写回：整份替换再落盘。
    pub fn replace_cfg(&self, new_cfg: Config) -> Result<(), String> {
        {
            let mut cur = self.cfg.lock().map_err(|_| "配置被占用".to_string())?;
            *cur = new_cfg.clone();
        }
        config::save(&new_cfg).map_err(|e| format!("保存配置失败：{e}"))
    }

    pub fn values_snapshot(&self) -> HashMap<i64, bool> {
        self.values.lock().map(|v| v.clone()).unwrap_or_default()
    }

    /// 拿云端客户端；凭据变了就换新的（旧的缓存会被新实例重新加载）。
    pub async fn client(&self) -> Result<tokio::sync::MutexGuard<'_, Option<(String, MiCloud)>>, String> {
        let cfg = self.cfg_snapshot();
        if cfg.user_id.trim().is_empty() || cfg.pass_token.trim().is_empty() {
            return Err("还没填账号 ID / 通行证".into());
        }
        if cfg.did.trim().is_empty() {
            return Err("还没填设备号".into());
        }
        let key = format!("{}|{}|{}", cfg.user_id.trim(), cfg.pass_token.trim(), cfg.did.trim());
        let mut guard = self.cloud.lock().await;
        let stale = match guard.as_ref() {
            Some((k, _)) => k != &key,
            None => true,
        };
        if stale {
            *guard = Some((
                key,
                MiCloud::new(&cfg.user_id, &cfg.pass_token, &cfg.did, config::cache_path()),
            ));
        }
        Ok(guard)
    }

    /// 丢掉当前云端客户端：下次拿的时候会重新登录一次（设置页「重新登录米家」用）。
    pub async fn drop_client(&self) {
        *self.cloud.lock().await = None;
    }

    pub fn set_online(&self, online: bool, err: Option<String>) {
        if let Ok(mut h) = self.health.lock() {
            h.online = online;
            if online {
                h.last_ok = Some(Instant::now());
                h.error = None;
            } else if let Some(e) = err {
                h.error = Some(e);
            }
        }
    }

    pub fn health_snapshot(&self) -> Health {
        self.health.lock().map(|h| h.clone()).unwrap_or_default()
    }

    pub async fn refresh_values(&self) -> Result<HashMap<i64, bool>, String> {
        let siids: Vec<i64> = {
            let cfg = self.cfg_snapshot();
            let mut list: Vec<i64> = cfg
                .tiles
                .iter()
                .filter(|t| t.hidden != Some(true))
                .map(|t| t.siid)
                .collect();
            list.sort_unstable();
            list.dedup();
            list
        };
        if siids.is_empty() {
            return Ok(HashMap::new());
        }
        let mut guard = self.client().await?;
        let Some((_, client)) = guard.as_mut() else {
            return Err("云端客户端未就绪".into());
        };
        match client.get_props(&siids).await {
            Ok(map) => {
                if let Ok(mut v) = self.values.lock() {
                    for (k, val) in map.iter() {
                        v.insert(*k, *val);
                    }
                }
                self.set_online(true, None);
                Ok(map)
            }
            Err(e) => {
                self.set_online(false, Some(e.clone()));
                Err(e)
            }
        }
    }

    pub async fn set_value(&self, siid: i64, on: bool) -> Result<(), String> {
        let mut guard = self.client().await?;
        let Some((_, client)) = guard.as_mut() else {
            return Err("云端客户端未就绪".into());
        };
        match client.set_prop(siid, on).await {
            Ok(()) => {
                if let Ok(mut v) = self.values.lock() {
                    v.insert(siid, on);
                }
                self.set_online(true, None);
                Ok(())
            }
            Err(e) => {
                self.set_online(false, Some(e.clone()));
                Err(e)
            }
        }
    }

    pub async fn probe(&self, limit: i64) -> Result<Vec<i64>, String> {
        let mut guard = self.client().await?;
        let Some((_, client)) = guard.as_mut() else {
            return Err("云端客户端未就绪".into());
        };
        client.probe_channels(limit).await
    }

    pub async fn devices(&self) -> Result<Vec<serde_json::Value>, String> {
        let mut guard = self.client().await?;
        let Some((_, client)) = guard.as_mut() else {
            return Err("云端客户端未就绪".into());
        };
        client.device_list().await
    }
}
