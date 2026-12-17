### Build marker check follows the locked install

The deploy image installs the app with the locked constraints file. The admin test that checks
the build-commit marker is written before the install now looks for that install line.
