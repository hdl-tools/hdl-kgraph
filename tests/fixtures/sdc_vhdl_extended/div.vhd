-- The divided clocks \Div\ (from ca) and \div\ (from cb); r goes from the
-- domain of \Div\ to cb.
library ieee; use ieee.std_logic_1164.all;
entity gen is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of gen is
  signal \Div\, \div\, r : std_logic;
begin
  process (ca) begin if rising_edge(ca) then \Div\ <= not \Div\; end if; end process;
  process (cb) begin if rising_edge(cb) then \div\ <= not \div\; end if; end process;
  process (\Div\) begin if rising_edge(\Div\) then r <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= r; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb, d0 : in std_logic; q0 : out std_logic); end entity;
architecture rtl of top is
begin
  U_X : entity work.gen port map (ca => ca, cb => cb, d => d0, q => q0);
end architecture;
