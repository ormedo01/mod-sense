Name:           mod-sense
Version:        1.0.0
Release:        1%{?dist}
Summary:        Linux Gaming Telemetry, Safe Fan Curve, Steam Launcher, Mod Manager & AI Optimizer
License:        MIT
BuildArch:      noarch

Requires:       python3
Requires:       python3-gobject
Requires:       python3-cairo
Requires:       python3-psutil
Requires:       gtk4
Requires:       libadwaita
Requires:       lm_sensors
Requires:       pciutils

%description
Modern GTK4/Libadwaita application for Linux gamers: real-time GPU/VRAM/CPU/RAM
pie charts with Watts & temperatures, Eco/Balanced/Performance power profiles,
safety-enforced fan curves, Steam game launcher, mod manager with automatic
backups, and hybrid OpenCode/OpenRouter AI optimization assistant.

%install
mkdir -p %{buildroot}%{_datadir}/mod-sense %{buildroot}%{_bindir}
cp -r %{_sourcedir}/mod_sense %{_sourcedir}/packs %{_sourcedir}/bin %{_sourcedir}/assets %{_sourcedir}/widgets %{buildroot}%{_datadir}/mod-sense/
chmod +x %{buildroot}%{_datadir}/mod-sense/bin/mod-sense %{buildroot}%{_datadir}/mod-sense/bin/mod-sense-launch %{buildroot}%{_datadir}/mod-sense/bin/mod-sense-ctl
ln -sf %{_datadir}/mod-sense/bin/mod-sense %{buildroot}%{_bindir}/mod-sense
ln -sf %{_datadir}/mod-sense/bin/mod-sense-launch %{buildroot}%{_bindir}/mod-sense-launch
ln -sf %{_datadir}/mod-sense/bin/mod-sense-ctl %{buildroot}%{_bindir}/mod-sense-ctl
install -Dm644 %{_sourcedir}/assets/mod-sense.svg %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/mod-sense.svg
for sz in 512 256 128 64 48; do
  install -Dm644 %{_sourcedir}/assets/icons/mod-sense-${sz}.png %{buildroot}%{_datadir}/icons/hicolor/${sz}x${sz}/apps/mod-sense.png
done
install -Dm644 %{_sourcedir}/assets/mod-sense.desktop %{buildroot}%{_datadir}/applications/mod-sense.desktop

%files
%{_bindir}/mod-sense
%{_bindir}/mod-sense-launch
%{_bindir}/mod-sense-ctl
%{_datadir}/mod-sense
%{_datadir}/icons/hicolor/*/apps/mod-sense.*
%{_datadir}/applications/mod-sense.desktop
