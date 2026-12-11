import 'package:material_ui/material_ui.dart';

class ColorRealityApp extends StatelessWidget {
  const ColorRealityApp({super.key});

  @override
  Widget build(BuildContext context) {
    return MaterialApp(
      title: 'ColorReality',
      theme: ThemeData(
        colorScheme: ColorScheme.fromSeed(seedColor: const Color(0xFF49665B)),
        scaffoldBackgroundColor: const Color(0xFFF7F3EB),
      ),
      home: const _StartScreen(),
    );
  }
}

class _StartScreen extends StatelessWidget {
  const _StartScreen();

  @override
  Widget build(BuildContext context) {
    final theme = Theme.of(context);
    return Scaffold(
      body: SafeArea(
        child: Center(
          child: SingleChildScrollView(
            padding: const EdgeInsets.all(24),
            child: ConstrainedBox(
              constraints: const BoxConstraints(maxWidth: 400),
              child: Column(
                mainAxisSize: MainAxisSize.min,
                crossAxisAlignment: CrossAxisAlignment.start,
                children: [
                  Icon(
                    Icons.color_lens_outlined,
                    color: theme.colorScheme.primary,
                    size: 40,
                  ),
                  const SizedBox(height: 16),
                  Text('ColorReality', style: theme.textTheme.headlineLarge),
                  const SizedBox(height: 8),
                  Text(
                    'Digital paint preview. Not a paint measurement.',
                    style: theme.textTheme.bodyLarge,
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}
