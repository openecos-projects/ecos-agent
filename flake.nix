{
  description = "OpenECOS headless MCP gateway";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      perSystem = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in {
      packages = perSystem (pkgs:
        let
          python = pkgs.python313;
          agent = pkgs.stdenvNoCC.mkDerivation {
            pname = "ecos-agent";
            version = (builtins.fromTOML (builtins.readFile ./pyproject.toml)).project.version;
            src = pkgs.lib.fileset.toSource {
              root = ./.;
              fileset = pkgs.lib.fileset.unions [ ./src ./scripts/build_zipapp.py ./contracts ./LICENSE ];
            };
            nativeBuildInputs = [ python pkgs.makeWrapper ];
            buildPhase = ''
              python3 scripts/build_zipapp.py
              python3 -I dist/ecos-agent.pyz contract check
            '';
            installPhase = ''
              install -Dm644 dist/ecos-agent.pyz "$out/libexec/ecos-agent.pyz"
              makeWrapper ${python}/bin/python3 "$out/bin/ecos-agent" \
                --add-flags "-I $out/libexec/ecos-agent.pyz"
              makeWrapper ${python}/bin/python3 "$out/bin/ecc-mcp" \
                --add-flags "-I $out/libexec/ecos-agent.pyz mcp"
              install -Dm644 LICENSE "$out/share/licenses/ecos-agent/LICENSE"
            '';
            meta = {
              mainProgram = "ecos-agent";
              license = pkgs.lib.licenses.asl20;
            };
          };
        in { default = agent; ecos-agent = agent; });
      devShells = perSystem (pkgs: {
        default = pkgs.mkShell {
          packages = with pkgs; [ python313 uv ruff basedpyright iverilog verilator ];
          UV_PYTHON = "${pkgs.python313}/bin/python3";
        };
      });
    };
}
