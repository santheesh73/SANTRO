use std::{
    env, fs,
    io::ErrorKind,
    path::{Path, PathBuf},
};

fn santro_home(configured: Option<&Path>, home: Option<&Path>) -> Result<PathBuf, String> {
    if let Some(path) = configured.filter(|path| !path.as_os_str().is_empty()) {
        if let Ok(suffix) = path.strip_prefix("~") {
            return home
                .map(|directory| directory.join(suffix))
                .ok_or_else(|| "Could not resolve the user's home directory.".into());
        }
        return Ok(path.to_owned());
    }
    home.map(|directory| directory.join(".santro"))
        .ok_or_else(|| "Could not resolve the user's home directory.".into())
}

#[tauri::command]
pub fn get_token() -> Result<Option<String>, String> {
    let configured = env::var_os("SANTRO_HOME").map(PathBuf::from);
    let home = santro_home(configured.as_deref(), dirs::home_dir().as_deref())?;
    match fs::read_to_string(home.join("auth_token")) {
        Ok(contents) => {
            let token = contents.trim();
            Ok((!token.is_empty()).then(|| token.to_owned()))
        }
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(_) => Err("Could not read the Santro Core access token file.".into()),
    }
}

#[tauri::command]
pub fn get_benchmark() -> Result<Option<String>, String> {
    let configured = env::var_os("SANTRO_HOME").map(PathBuf::from);
    let home = santro_home(configured.as_deref(), dirs::home_dir().as_deref())?;
    match fs::read_to_string(home.join("benchmark.json")) {
        Ok(contents) => Ok(Some(contents)),
        Err(error) if error.kind() == ErrorKind::NotFound => Ok(None),
        Err(_) => Err("Could not read the Santro hardware benchmark file.".into()),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn resolves_default_and_configured_home() {
        let home = Path::new("user");
        assert_eq!(santro_home(None, Some(home)).unwrap(), home.join(".santro"));
        assert_eq!(
            santro_home(Some(Path::new("custom")), Some(home)).unwrap(),
            PathBuf::from("custom")
        );
        assert_eq!(
            santro_home(Some(Path::new("~/custom")), Some(home)).unwrap(),
            home.join("custom")
        );
    }
}
