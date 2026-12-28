<?php
/**
 * Theme setup.
 *
 * @package Halfmoon
 */

add_action(
	'after_setup_theme',
	static function () {
		add_theme_support( 'title-tag' );
		add_theme_support( 'post-thumbnails' );
		register_nav_menus( array( 'primary' => 'Primary' ) );
	}
);

add_action(
	'wp_enqueue_scripts',
	static function () {
		wp_enqueue_style( 'halfmoon', get_stylesheet_uri(), array(), wp_get_theme()->get( 'Version' ) );
	}
);
