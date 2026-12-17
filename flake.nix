{
  description = "A simple token based voting system";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
  };

  outputs =
    { self, nixpkgs }:
    let
      inherit (nixpkgs) lib;
      forEachSystem = lib.genAttrs [ "x86_64-linux" ];
      pkgs = forEachSystem (system: nixpkgs.legacyPackages.${system});

      # Only for the dev shell and the checks. A deployment brings its own
      # Python environment, matching its uwsgi.
      pythonEnv =
        system:
        pkgs.${system}.python3.withPackages (ps: [
          ps.django
          ps.psycopg2
        ]);

      # Run the test suite on a writable copy of the packaged source.
      # `setup` runs first and may export DEMOCKRAZY_DB_* variables.
      testCheck =
        system: name: setup:
        with pkgs.${system};
        runCommand "demockrazy-${name}"
          {
            nativeBuildInputs = [
              (pythonEnv system)
              postgresql
            ];
          }
          ''
            ${setup}
            cp -r ${self.packages.${system}.default}/share/demockrazy app
            chmod -R u+w app
            cd app
            python3 manage.py check
            python3 manage.py makemigrations --check --dry-run
            python3 manage.py test --noinput
            touch $out
          '';
    in
    {
      formatter = forEachSystem (system: pkgs.${system}.nixfmt);

      devShells = forEachSystem (
        system: with pkgs.${system}; {
          default = mkShell {
            name = "demockrazy-env";
            # No Python tools here besides the environment itself: their setup hook would put
            # their own packages on PYTHONPATH. Run django-upgrade with `nix run nixpkgs#django-upgrade`.
            packages = [
              (pythonEnv system)
              ruff
              nixfmt
            ];
          };
        }
      );

      # The application source, laid out as the NixOS module expects it:
      # $out/share/demockrazy with manage.py and demockrazy/wsgi.py.
      packages = forEachSystem (
        system: with pkgs.${system}; {
          default = stdenvNoCC.mkDerivation {
            pname = "demockrazy";
            # nixpkgs style: 0-unstable-YYYY-MM-DD, from the date of the last commit.
            version =
              let
                date = self.lastModifiedDate or "19700101";
              in
              "0-unstable-${lib.substring 0 4 date}-${lib.substring 4 2 date}-${lib.substring 6 2 date}";
            src = lib.fileset.toSource {
              root = ./.;
              fileset = lib.fileset.unions [
                ./manage.py
                ./demockrazy
                ./vote
                ./LICENSE
              ];
            };
            installPhase = ''
              mkdir -p $out/share/demockrazy
              cp -R . $out/share/demockrazy
            '';
            meta = {
              description = "A simple token based voting system";
              license = lib.licenses.wtfpl;
              platforms = lib.platforms.all;
            };
          };
        }
      );

      # The local replacement for CI: `nix flake check`.
      checks = forEachSystem (system: {
        package = self.packages.${system}.default;
        # Lint and formatting, on the files ruff and nixfmt look at.
        style =
          with pkgs.${system};
          runCommand "demockrazy-style"
            {
              nativeBuildInputs = [
                ruff
                nixfmt
              ];
              src = lib.fileset.toSource {
                root = ./.;
                fileset = lib.fileset.unions [
                  ./pyproject.toml
                  ./flake.nix
                  ./manage.py
                  (lib.fileset.fileFilter (file: file.hasExt "py") ./demockrazy)
                  (lib.fileset.fileFilter (file: file.hasExt "py") ./vote)
                ];
              };
            }
            ''
              cd $src
              ruff check --no-cache .
              ruff format --check --no-cache .
              nixfmt --check flake.nix
              touch $out
            '';
        tests-sqlite = testCheck system "tests-sqlite" "";
        tests-postgresql = testCheck system "tests-postgresql" ''
          export PGDATA=$TMPDIR/pgdata PGHOST=$TMPDIR/pgsocket
          mkdir -p $PGHOST
          initdb --username=postgres --auth=trust >/dev/null
          pg_ctl start --wait --log=$TMPDIR/postgres.log \
            --options="-c listen_addresses= -c unix_socket_directories=$PGHOST"
          trap 'pg_ctl stop --mode=fast' EXIT
          createdb --username=postgres demockrazy
          export DEMOCKRAZY_DB_ENGINE=postgresql DEMOCKRAZY_DB_NAME=demockrazy \
            DEMOCKRAZY_DB_USER=postgres DEMOCKRAZY_DB_HOST=$PGHOST
        '';
      });
    };
}
