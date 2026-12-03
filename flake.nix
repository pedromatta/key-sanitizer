{
  description = "key-sanitizer: typing signal for desktop companion games without keylogging";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAllSystems = f:
        nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      packages = forAllSystems (pkgs: rec {
        key-sanitizer = import ./default.nix { inherit pkgs; };
        default = key-sanitizer;
      });

      apps = forAllSystems (pkgs: {
        default = {
          type = "app";
          program = nixpkgs.lib.getExe self.packages.${pkgs.stdenv.hostPlatform.system}.default;
        };
      });

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = [
            (pkgs.python3.withPackages (ps: [ ps.evdev ]))
            pkgs.xdotool
            pkgs.shellcheck
          ];
        };
      });

      overlays.default = final: _prev: {
        key-sanitizer = import ./default.nix { pkgs = final; };
      };
    };
}
