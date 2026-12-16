# demockrazy

A simple token based voting system


# Setup

clone the repository

## on nixOS
in root directory

run `nix develop` (or `direnv allow`, `.envrc` loads the flake)


run `./manage.py makemigrations`

run `./manage.py migrate`

run `./manage.py runserver`


app can be found on localhost, port 8000

run `./manage.py test` for the tests (after `makemigrations`; they send mail to a local fake SMTP server)
