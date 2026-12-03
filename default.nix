# Usable standalone (`nix-build`) and from flake.nix.
{ pkgs ? import <nixpkgs> { } }:

let
  inherit (pkgs) lib;
  py = pkgs.python3.withPackages (ps: [ ps.evdev ]);
in
pkgs.stdenvNoCC.mkDerivation {
  pname = "key-sanitizer";
  version = "1.0.0";

  src = lib.cleanSource ./.;

  nativeBuildInputs = [ pkgs.makeWrapper ];
  dontBuild = true;

  installPhase = ''
    runHook preInstall

    install -Dm755 src/key_sanitizer.py $out/libexec/key-sanitizer/key_sanitizer.py

    # python3 with evdev; xdotool on PATH
    makeWrapper ${py}/bin/python3 $out/bin/key-sanitizer \
      --add-flags $out/libexec/key-sanitizer/key_sanitizer.py \
      --prefix PATH : ${lib.makeBinPath [ pkgs.xdotool ]}

    install -Dm755 scripts/steam-wrapper.sh $out/bin/key-sanitizer-steam
    wrapProgram $out/bin/key-sanitizer-steam \
      --set KEY_SANITIZER $out/bin/key-sanitizer

    install -Dm644 contrib/70-key-sanitizer.rules \
      $out/lib/udev/rules.d/70-key-sanitizer.rules

    runHook postInstall
  '';

  meta = {
    description = "Privacy-preserving typing signal for desktop companion games on Wayland";
    license = lib.licenses.mit;
    platforms = lib.platforms.linux;
    mainProgram = "key-sanitizer";
  };
}
