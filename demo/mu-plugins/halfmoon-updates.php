<?php
/**
 * Plugin Name: Halfmoon update server (demo)
 * Description: Answers update checks from a local folder, so tests run the real WordPress updater without a network.
 *
 * @package Halfmoon
 */

defined( 'ABSPATH' ) || exit;

function halfmoon_offer( string $kind ): string {
	$offers = json_decode( (string) file_get_contents( HALFMOON_RELEASES . '/offers.json' ), true );
	return (string) ( $offers[ $kind ] ?? '' );
}

add_filter(
	'update_plugins_updates.halfmoon.invalid',
	static function ( $update, array $data ) {
		$version = halfmoon_offer( 'plugin' );
		if ( '' === $version ) {
			return $update;
		}
		return array(
			'slug'    => 'halfmoon-orders',
			'version' => $version,
			'package' => HALFMOON_RELEASES . "/halfmoon-orders-$version.zip",
		);
	},
	10,
	2
);

add_filter(
	'update_themes_updates.halfmoon.invalid',
	static function ( $update ) {
		$version = halfmoon_offer( 'theme' );
		if ( '' === $version ) {
			return $update;
		}
		return array(
			'theme'   => 'halfmoon',
			'version' => $version,
			'url'     => 'https://updates.halfmoon.invalid/halfmoon',
			'package' => HALFMOON_RELEASES . "/halfmoon-$version.zip",
		);
	}
);

// Keep api.wordpress.org out of the tests: it answers "nothing new" at once.
add_filter(
	'pre_http_request',
	static function ( $response, $args, $url ) {
		if ( defined( 'HALFMOON_ONLINE' ) || 'api.wordpress.org' !== wp_parse_url( $url, PHP_URL_HOST ) ) {
			return $response;
		}
		$core   = halfmoon_offer( 'core' );
		$offers = '' === $core ? array() : array(
			array(
				'response' => 'upgrade',
				'version'  => $core,
				'current'  => $core,
				'locale'   => 'en_US',
				'download' => "https://downloads.wordpress.org/release/wordpress-$core.zip",
				'packages' => array( 'full' => "https://downloads.wordpress.org/release/wordpress-$core.zip" ),
			),
		);
		return array(
			'headers'  => array(),
			'body'     => (string) wp_json_encode(
				array( 'plugins' => array(), 'themes' => array(), 'translations' => array(), 'no_update' => array(), 'offers' => $offers )
			),
			'response' => array( 'code' => 200, 'message' => 'OK' ),
			'cookies'  => array(),
			'filename' => null,
		);
	},
	10,
	3
);

// Lets a test kill the update while the old files are already gone.
add_filter(
	'upgrader_clear_destination',
	static function ( $removed ) {
		$flag = HALFMOON_RELEASES . '/pause';
		if ( file_exists( $flag ) ) {
			file_put_contents( HALFMOON_RELEASES . '/paused', '1' );
			sleep( 60 );
		}
		return $removed;
	}
);
