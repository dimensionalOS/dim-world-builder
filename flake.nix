{
    description = "dim-world-builder: build worlds for simulated robots and export them for dimos sim2, as a dimOS Desktop app (`nix build .#dimosApp`)";
    # nixos-25.11's deno is 2.6.10, the version dimos pins for its cockpit
    inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.11";
    # usdcam's dependencies need a newer Rust than 25.11's
    inputs.nixpkgs-rust.url = "github:NixOS/nixpkgs/nixos-unstable";
    nixConfig = {
        extra-substituters = [ "https://dimos-desktop.cachix.org" ];
        extra-trusted-public-keys = [ "dimos-desktop.cachix.org-1:A4P35aGJGmCan92LWyamtSFXMqaVE+VRFYnrJ8QMTeQ=" ];
    };
    outputs = { self, nixpkgs, nixpkgs-rust }:
        let
            systems = [ "aarch64-darwin" "x86_64-darwin" "x86_64-linux" "aarch64-linux" ];
            forAll = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
            files = pkgs: paths: pkgs.lib.fileset.toSource { root = ./.; fileset = pkgs.lib.fileset.unions paths; };
            # the server's start line: deno for the server, uv for the cooker (it fetches its own CPython and the locked
            # wheels into the app's data folder on the first import, so nothing here is platform-specific but the binaries)
            serverLine = target: server: frontend: usdcam: zenohDeno: ''
                export PATH=${target.uv}/bin:$PATH
                exec ${target.deno}/bin/deno run -A --no-lock ${server}/backend/main.ts --frontend ${frontend} --uv ${target.uv}/bin/uv --zenoh-deno ${zenohDeno}/mod.ts ${if usdcam == null then "" else "--usdcam ${usdcam}/bin/usdcam"} "$@"
            '';
            # zenoh-deno (zenoh in the server's own process), from its release tarball: the module plus every platform's native
            # library, loaded from beside the module, so the server needs no network. It sends the Rust render's frames to the
            # page (as video, through Desktop's zenoh-gateway). To update: the version and the tarball's hash (SHA256SUMS, as SRI).
            zenohDenoFor = pkgs: pkgs.runCommand "zenoh-deno-0.1.2" { } ''
                mkdir $out
                tar xzf ${pkgs.fetchurl {
                    url = "https://github.com/jeff-hykin/zenoh-deno/releases/download/v0.1.2/zenoh-deno-v0.1.2.tar.gz";
                    hash = "sha256-fmkmWoRVSJ/sgbIr98i+yV2lyZTPcaCh/FXkzv/sSE0=";
                }} -C $out --strip-components=1
            '';
            # usdcam (crates.io, github.com/jeff-hykin/usdcam): the Rust render of a world's USD from the editor's camera
            usdcamFor = pkgs: let rust = nixpkgs-rust.legacyPackages.${pkgs.stdenv.hostPlatform.system}; in rust.rustPlatform.buildRustPackage rec {
                pname = "usdcam";
                version = "0.1.6";
                src = pkgs.fetchFromGitHub {
                    owner = "jeff-hykin";
                    repo = "usdcam";
                    rev = "v${version}";
                    hash = "sha256-XsK8PEHjJTpHma83F7hnDVqzDyK8UFCqKMgHOy+s3V4=";
                };
                cargoLock.lockFile = "${src}/Cargo.lock";
                doCheck = false;
                # wgpu loads Vulkan at run time on Linux (Mesa's lavapipe when there is no GPU)
                nativeBuildInputs = pkgs.lib.optionals pkgs.stdenv.isLinux [ pkgs.makeWrapper ];
                postFixup = pkgs.lib.optionalString pkgs.stdenv.isLinux ''
                    wrapProgram $out/bin/usdcam --prefix LD_LIBRARY_PATH : ${pkgs.lib.makeLibraryPath [ pkgs.vulkan-loader ]} \
                        --set-default VK_ICD_FILENAMES ${pkgs.mesa}/share/vulkan/icd.d/lvp_icd.${pkgs.stdenv.hostPlatform.uname.processor}.json
                '';
            };
            # bin/dimos-app-server for <arch> Linux, written on any machine: its bash, deno and uv are the target's
            linuxApp = pkgs: arch: server: frontend: zenohDeno:
                let linux = nixpkgs.legacyPackages."${arch}-linux"; in
                pkgs.writeTextFile {
                    name = "dimos-app-server-${arch}-linux";
                    destination = "/bin/dimos-app-server";
                    executable = true;
                    # usdcam isn't cross-built here: a Linux install finds it on the PATH (CI builds the native app with it)
                    text = "#!${linux.runtimeShell}\n${serverLine linux server frontend null zenohDeno}\n";
                };
        in {
            packages = forAll (pkgs:
                let
                    denoEnv = "export HOME=$TMPDIR DENO_DIR=$TMPDIR/deno DENO_NO_UPDATE_CHECK=1 DENO_NO_PROMPT=1";
                    # `deno install --frozen` (deno.lock pins every package) with network, so fixed-output. Its hash is per
                    # build machine (vite's native rollup and esbuild differ by OS and CPU): `deno task update-hashes` refreshes
                    # this machine's after deno.json or deno.lock change.
                    frontendModules = pkgs.stdenvNoCC.mkDerivation {
                        name = "dim-world-builder-frontend-modules";
                        src = files pkgs [ ./deno.json ./deno.lock ];
                        nativeBuildInputs = [ pkgs.deno ];
                        buildPhase = ''
                            ${denoEnv}
                            export SSL_CERT_FILE=${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt
                            deno install --frozen
                            # deno's own record of the install: not needed, and not byte-identical between installs
                            rm -f node_modules/.deno/.setup-cache.bin
                        '';
                        installPhase = "cp -R node_modules $out";
                        dontFixup = true;
                        outputHashMode = "recursive";
                        outputHashAlgo = "sha256";
                        outputHash = {
                            aarch64-darwin = "sha256-38Ew3qwupjrYF18qXYnDoDst1Cc3AwNiLIbkZRI9glA=";
                            x86_64-darwin = "";
                            x86_64-linux = "sha256-/VZfnn9Y9RtseSP37OHn6EFBakoUM0kwEv+lyzqrV6Y=";
                            aarch64-linux = "sha256-T81IQRFu/s9xl66LxPpZQbyiw166CaX5+4K7KVIbXXw=";
                        }.${pkgs.stdenv.hostPlatform.system};
                    };

                    pageFiles = files pkgs [ ./deno.json ./deno.lock ./index.html ./vite.config.ts ./tsconfig.json ./tools/esm_fetch.ts ./src ];
                    # dimos-react's source at its tag (tools/esm_fetch.ts): a vite build with network that
                    # keeps only what it fetched, so fixed-output; the same on every system. `deno task update-hashes` refreshes it.
                    frontendEsm = pkgs.stdenvNoCC.mkDerivation {
                        name = "dim-world-builder-frontend-esm";
                        src = pageFiles;
                        nativeBuildInputs = [ pkgs.deno ];
                        buildPhase = ''
                            ${denoEnv}
                            export SSL_CERT_FILE=${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt
                            cp -R ${frontendModules} node_modules
                            chmod -R u+w node_modules
                            THEME_TEST=0 ESM_CACHE=$TMPDIR/esm deno run -A --cached-only --node-modules-dir=manual npm:vite build --logLevel warn
                        '';
                        installPhase = "cp -R $TMPDIR/esm $out";
                        dontFixup = true;
                        outputHashMode = "recursive";
                        outputHashAlgo = "sha256";
                        outputHash = "sha256-cpJMQWOsfeUo1NY/gbT+9QN0SeB8IcnxgNkD5RP9c1U=";
                    };

                    # the page: React + Vite against those modules and that dimos-react cache, offline (plain JS once built, so one build serves every target)
                    frontend = pkgs.stdenvNoCC.mkDerivation {
                        name = "dim-world-builder-frontend";
                        src = pageFiles;
                        nativeBuildInputs = [ pkgs.deno ];
                        buildPhase = ''
                            ${denoEnv}
                            cp -R ${frontendModules} node_modules
                            chmod -R u+w node_modules
                            THEME_TEST=0 ESM_CACHE=${frontendEsm} ESM_OFFLINE=1 deno run -A --cached-only --node-modules-dir=manual npm:vite build
                        '';
                        installPhase = "cp -R dist $out";
                    };
                in
                rec {
                inherit frontend frontendModules frontendEsm;
                # the server and what it reads: the shared world model, the asset library, the cooker's locked project
                server = files pkgs [ ./backend ./src/world ./assets ./cooker/pyproject.toml ./cooker/uv.lock ./cooker/cook.py ./cooker/usd_world.py ./cooker/usd_worker.py ./cooker/levels.py ];
                usdcam = usdcamFor pkgs;
                zenohDeno = zenohDenoFor pkgs;
                dimosApp = pkgs.writeShellScriptBin "dimos-app-server" (serverLine pkgs server frontend usdcam zenohDeno);
                default = dimosApp;
                dimosApp-aarch64-linux = linuxApp pkgs "aarch64" server frontend zenohDeno;
                dimosApp-x86_64-linux = linuxApp pkgs "x86_64" server frontend zenohDeno;
            });
        };
}
