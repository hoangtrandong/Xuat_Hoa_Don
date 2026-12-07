import 'package:flutter/material.dart';
import 'package:flutter/services.dart';

import 'app_store.dart';
import 'core/auth_service.dart';
import 'screens/app_shell.dart';
import 'screens/login_screen.dart';
import 'theme.dart';

Future<void> main() async {
  WidgetsFlutterBinding.ensureInitialized();
  SystemChrome.setSystemUIOverlayStyle(
    const SystemUiOverlayStyle(
      statusBarColor: Colors.transparent,
      statusBarIconBrightness: Brightness.dark,
    ),
  );
  await AuthService.instance.init();
  runApp(const DmsSalesApp());
}

class DmsSalesApp extends StatelessWidget {
  const DmsSalesApp({super.key});

  @override
  Widget build(BuildContext context) {
    return AppStoreScope(
      store: AppStore.instance,
      child: MaterialApp(
        title: 'DMS Mobile',
        debugShowCheckedModeBanner: false,
        theme: buildTheme(),
        home: ListenableBuilder(
          listenable: AuthService.instance,
          builder: (context, _) {
            if (!AuthService.instance.isAuthenticated) {
              return const LoginScreen();
            }
            return const AppShell();
          },
        ),
      ),
    );
  }
}
