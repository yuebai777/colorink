fn main() {
    println!("cargo:rerun-if-changed=../file_version_info.txt");
    let version = include_str!("../file_version_info.txt")
        .split_once("filevers=(")
        .unwrap()
        .1
        .split_once(')')
        .unwrap()
        .0
        .split(',')
        .map(|part| part.trim().parse::<u16>().unwrap())
        .collect::<Vec<_>>();
    assert_eq!(version.len(), 4);
    let packed = version
        .iter()
        .fold(0u64, |acc, x| (acc << 16) | u64::from(*x));
    let display = version
        .iter()
        .map(u16::to_string)
        .collect::<Vec<_>>()
        .join(".");
    winresource::WindowsResource::new()
        .set("CompanyName", "Colorink")
        .set("ProductName", "Colorink")
        .set("InternalName", "ColorinkWatcher")
        .set("OriginalFilename", "ColorinkWatcher.exe")
        .set("FileDescription", "Colorink Drawing App Startup Helper")
        .set("FileVersion", &display)
        .set("ProductVersion", &display)
        .set_version_info(winresource::VersionInfo::FILEVERSION, packed)
        .set_version_info(winresource::VersionInfo::PRODUCTVERSION, packed)
        .compile()
        .expect("Windows SDK resource compiler required");
}
