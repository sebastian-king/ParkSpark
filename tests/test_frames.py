import pytest

from parkspark.frames import decode_line, parse_frame


class TestGoodFrames:
    def test_parses_a_normal_frame(self):
        # Six sensors, as the multi-sensor sketch actually prints them:
        # the reading then "-", for each one.
        assert parse_frame("412-98-377-401-55-390-") == [412, 98, 377, 401, 55, 390]

    def test_parses_a_single_sensor(self):
        assert parse_frame("512") == [512]

    def test_tolerates_the_trailing_newline_pyserial_leaves_on(self):
        assert parse_frame("412-98-\r\n") == [412, 98]

    def test_a_single_reading_needs_no_separator(self):
        assert parse_frame("412") == [412]

    def test_accepts_the_ends_of_the_adc_range(self):
        assert parse_frame("0-1023-") == [0, 1023]


class TestBadFrames:
    @pytest.mark.parametrize("line", ["", "   ", "\n", None])
    def test_empty_input_gives_nothing(self, line):
        assert parse_frame(line) is None

    def test_rejects_a_reading_above_the_10_bit_range(self):
        assert parse_frame("412-1024-") is None

    def test_rejects_non_numeric_junk(self):
        # The first bytes after opening the port are often a partial line.
        assert parse_frame("Hello From Arduino!") is None

    def test_rejects_a_half_written_first_line(self):
        assert parse_frame("12-fff-") is None

    def test_rejects_a_leading_separator(self):
        # "-" is the field separator, so a leading one means the frame
        # began mid-number rather than carrying a negative reading.
        assert parse_frame("-5-10-") is None

    def test_rejects_non_ascii_digits(self):
        # str.isdigit() is true for these and int() accepts them.
        assert parse_frame("١٢٠-") is None


class TestDecodeLine:
    def test_decodes_bytes_off_the_port(self):
        assert decode_line(b"412-98-377-\r\n") == [412, 98, 377]

    def test_rejects_undecodable_bytes(self):
        assert decode_line(b"\xff\xfe\x00") is None

    def test_rejects_a_str_instead_of_bytes(self):
        assert decode_line("412-98-") is None

    def test_rejects_a_gap_in_the_middle(self):
        # "412--377-" means the middle reading never made it. Skipping the
        # gap would shift every space after it by one.
        assert parse_frame("412--377-") is None


class TestTruncation:
    """A complete multi-sensor frame ends in a separator; a cut-off one does not.

    ParkUNT_Arduino_Multiple.ino prints the reading then "-" for every
    sensor, so the trailing separator is the only evidence of truncation
    the format carries.
    """

    def test_a_complete_multi_sensor_frame_is_accepted(self):
        assert parse_frame("412-98-377-401-55-390-") == [412, 98, 377, 401, 55, 390]

    def test_a_frame_cut_short_is_refused(self):
        # Without this a six-space lot silently reports three, and space 3
        # gets the bogus value 37.
        assert parse_frame("412-98-37") is None

    def test_a_frame_cut_at_a_separator_is_refused(self):
        assert parse_frame("412-98-377") is None

    def test_a_single_sensor_frame_has_no_separator_and_is_accepted(self):
        # ParkUNT_Arduino_Single.ino prints the reading and nothing else.
        assert parse_frame("412") == [412]

    def test_a_single_sensor_frame_with_a_separator_still_works(self):
        assert parse_frame("412-") == [412]
