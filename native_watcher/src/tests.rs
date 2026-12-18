use super::*;

#[test]
fn require_explicit_consent() {
    for raw in [
        "{}",
        r#"{"openAtLogin":false,"schemaVersion":11,"drawingStartupPaths":["D:\\sai2.exe"]}"#,
        r#"{"openAtLogin":true,"schemaVersion":10,"drawingStartupPaths":["D:\\sai2.exe"]}"#,
        r#"{"openAtLogin":false,"schemaVersion":10,"drawingStartupPaths":["sai2.exe"]}"#,
    ] {
        assert!(parse_settings(raw).is_none());
    }
}

#[test]
fn match_exact_path_only() {
    let targets = parse_settings(
        r#"{"openAtLogin":false,"schemaVersion":10,"drawingStartupPaths":["D:\\画 图\\sai2.exe"]}"#,
    )
    .unwrap();
    assert!(targets.contains(&normalize(r"\\?\d:\画 图\SAI2.EXE")));
    assert!(!targets.contains(&normalize(r"D:\sai2.exe")));
}

#[test]
fn shared_cases() {
    let cases: serde_json::Value =
        serde_json::from_str(include_str!("../path_cases.json")).unwrap();
    for pair in cases["valid"].as_array().unwrap() {
        assert_eq!(target_path(pair[0].as_str().unwrap()).unwrap(), pair[1]);
    }
    for bad in cases["invalid"].as_array().unwrap() {
        assert!(target_path(bad.as_str().unwrap()).is_none(), "{bad}");
    }
    for bad in cases["invalid_config"].as_array().unwrap() {
        assert!(parse_settings(&bad.to_string()).is_none());
    }
}

#[test]
fn fixed_layout() {
    for dir in [r"D:\App\_internal\watcher", r"D:\App\Colorink.watcher"] {
        assert_eq!(
            main_path(&Path::new(dir).join("ColorinkWatcher.exe")).unwrap(),
            Path::new(r"D:\App\Colorink.exe")
        );
    }
    for path in [
        r"D:\App\watcher\ColorinkWatcher.exe",
        r"D:\App\Colorink.watcher\other.exe",
    ] {
        assert!(main_path(Path::new(path)).is_none());
    }
}

#[test]
fn real_process_snapshot() {
    let me = std::process::id();
    let user = User::current().unwrap();
    let mut targets = HashSet::new();
    targets.insert(normalize(
        std::env::current_exe().unwrap().to_str().unwrap(),
    ));
    let excluded = snapshot(&targets).unwrap();
    let id = process_id(me).unwrap();
    assert!(excluded.contains(&id));
    assert!(candidate(me, &user, &targets, &excluded).is_none());
    let mut old = HashSet::new();
    old.insert((me, id.1 - 1));
    assert!(candidate(me, &user, &targets, &old).is_some());
    let path = targets.into_iter().next().unwrap();
    let other = HashSet::from([format!(r"D:\other\{}", path.rsplit('\\').next().unwrap())]);
    assert!(candidate(me, &user, &other, &old).is_none());
    let different_session = User {
        session: user.session.wrapping_add(1),
        ..user
    };
    let right_path = HashSet::from([path]);
    assert!(candidate(me, &different_session, &right_path, &old).is_none());
    assert!(snapshot_pids(&[me], different_session.session)
        .unwrap()
        .is_empty());
}

#[test]
fn only_login_or_handoff() {
    assert_eq!(mode(&[]), Some(None));
    assert_eq!(mode(&["--after-exit", "123"]), Some(Some(123)));
    for bad in [
        &["--after-exit", "0"][..],
        &["--run", "other.exe"],
        &["--after-exit"],
        &["--after-exit", "1", "other.exe"],
    ] {
        assert!(mode(bad).is_none());
    }
}

#[test]
fn lifecycle_signals() {
    let name = format!(r"Local\ColorinkWatcherTest_{}", id());
    assert_eq!(signaled(&name), Some(false));
    let handle = event(&name).unwrap();
    assert_eq!(signaled(&name), Some(false));
    signal(&name).unwrap();
    assert_eq!(signaled(&name), Some(true));
    drop(handle);
    assert_eq!(signaled(&name), Some(false));
}

#[test]
fn duplicate_startup_fields_are_ambiguous() {
    let input = r#"{"openAtLogin":true,"openAtLogin":false,"schemaVersion":10,"drawingStartupPaths":["D:\\画 图\\sai2.exe"]}"#;
    assert!(parse_settings(input).is_none());
}

#[test]
fn incomplete_handoff_snapshot_cannot_acknowledge_readiness() {
    assert!(snapshot_pids(&[id(), u32::MAX], session(id()).unwrap()).is_none());
}

#[test]
fn read_an_existing_local_target_but_reject_a_missing_one() {
    let local = std::env::current_exe().unwrap();
    let config = local.with_extension(format!("test-{}.json", id()));
    let make = |path: &Path| {
        serde_json::json!({
            "openAtLogin":false, "schemaVersion":10, "drawingStartupPaths":[path],
            "other":[{"nested":"ignored"}]
        })
        .to_string()
    };
    std::fs::write(&config, make(&local)).unwrap();
    assert!(read_settings(&config)
        .unwrap()
        .contains(&normalize(local.to_str().unwrap())));
    std::fs::write(&config, make(&config.with_extension("missing.exe"))).unwrap();
    assert!(read_settings(&config).is_none());
    std::fs::remove_file(config).unwrap();
}

#[test]
fn json_object_required_even_if_array_looks_like_settings() {
    assert!(parse_settings(r#"[false,10,["D:\\sai2.exe"]]"#).is_none());
}

#[test]
fn accept_utf8_bom_like_colorink() {
    let input = "\u{feff}".to_owned()
        + r#"{"openAtLogin":false,"schemaVersion":10,"drawingStartupPaths":["D:\\sai2.exe"]}"#;
    assert!(parse_settings(&input).is_some());
}

#[test]
fn local_drive_types_match_picker() {
    for (kind, ok) in [false, false, true, true, false, false, true]
        .into_iter()
        .enumerate()
    {
        assert_eq!(local_drive_type(kind as u32), ok);
    }
}
