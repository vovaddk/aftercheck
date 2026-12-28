<?php
/**
 * Plugin Name: Halfmoon noise (demo)
 * Description: Everything that makes honest pages differ from one load to the next.
 *
 * @package Halfmoon
 */

defined( 'ABSPATH' ) || exit;

// The clock on the server, a list in random order and an advert that changes size.
add_action(
	'halfmoon_sidebar',
	static function () {
		echo '<p class="served">Fresh at ' . esc_html( gmdate( 'H:i:s' ) ) . '</p>';
		echo '<h2>Read next</h2><ul class="related">';
		foreach ( get_posts( array( 'orderby' => 'rand', 'numberposts' => 4 ) ) as $item ) {
			echo '<li><a href="' . esc_url( get_permalink( $item ) ) . '">' . esc_html( get_the_title( $item ) ) . '</a></li>';
		}
		echo '</ul>';
		$height = wp_rand( 6, 12 ) * 10;
		$hue    = wp_rand( 0, 359 );
		printf(
			'<div class="advert" style="height:%dpx;background:hsl(%d 60%% 70%%)">Advert %d</div>',
			(int) $height,
			(int) $hue,
			(int) wp_rand( 100, 999 )
		);
	}
);

// A slider, a clock in the browser, an endless animation and a cookie banner.
add_action(
	'wp_footer',
	static function () {
		if ( is_front_page() ) {
			?>
			<div class="slider" data-slider><b>Slide 1: morning bread</b><b hidden>Slide 2: noon soup</b><b hidden>Slide 3: evening cake</b></div>
			<?php
		}
		?>
		<p>Your time: <span data-clock></span> <span class="pulse">open</span></p>
		<div id="cookie-banner"><p>We use cookies.</p><button type="button">Accept cookies</button></div>
		<style>
			#cookie-banner { position: fixed; inset: auto 0 0; padding: 1rem; color: #fff; background: #000c; }
			.pulse { display: inline-block; animation: pulse 1.3s infinite alternate; }
			@keyframes pulse { to { transform: translateX(40px); opacity: 0.2; } }
			.slider { padding: 3rem 5vw; background: #e9d3b0; }
		</style>
		<script>
			(function () {
				const clock = document.querySelector('[data-clock]');
				const tick = function () { clock.textContent = new Date().toISOString().slice(11, 19); };
				tick();
				setInterval(tick, 1000);
				const slides = document.querySelectorAll('[data-slider] b');
				let current = Math.floor(Math.random() * slides.length);
				const show = function () { slides.forEach(function (s, i) { s.hidden = i !== current; }); };
				if (slides.length) {
					show();
					setInterval(function () { current = (current + 1) % slides.length; show(); }, 700);
				}
			})();
		</script>
		<?php
	},
	5
);
