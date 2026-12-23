-- Black boxes in a loop that runs 0 to \W\ - 1 = 1 (\w\ is 4): \A\ is on the
-- architecture's \s\, \B\ on the \S\ each iteration declares. Both signals go
-- from ca to cb.
library ieee; use ieee.std_logic_1164.all;
entity top is
  generic (\W\ : integer := 2; \w\ : integer := 4);
  port (ca, cb, d : in std_logic; q, r : out std_logic);
end entity;
architecture rtl of top is
  component BBCell is port (\A\, \B\ : in std_logic); end component;
  signal \s\ : std_logic;
begin
  process (ca) begin if rising_edge(ca) then \s\ <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= \s\; end if; end process;
  \G\ : for \I\ in 0 to \W\ - 1 generate
    signal \S\ : std_logic;
  begin
    process (ca) begin if rising_edge(ca) then \S\ <= d; end if; end process;
    process (cb) begin if rising_edge(cb) then r <= \S\; end if; end process;
    \U_BB\ : BBCell port map (\A\ => \s\, \B\ => \S\);
  end generate;
end architecture;
