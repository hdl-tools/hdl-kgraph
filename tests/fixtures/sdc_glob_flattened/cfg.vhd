-- #418: a configuration binds the real u_x_c to leaf_a (holds n) and u_x_m
-- to mid; u_x/y_z also holds n.
library ieee; use ieee.std_logic_1164.all;
entity leaf_a is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of leaf_a is signal n : std_logic;
begin
  process (ca) begin if rising_edge(ca) then n <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= n; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity mid is port (ca, cb, d : in std_logic; q : out std_logic); end entity;
architecture rtl of mid is
begin
  y_z : entity work.leaf_a port map (ca => ca, cb => cb, d => d, q => q);
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb, d0 : in std_logic; q0, q1, q2 : out std_logic); end entity;
architecture rtl of top is
  component comp is port (ca, cb, d : in std_logic; q : out std_logic); end component;
  component comp2 is port (ca, cb, d : in std_logic; q : out std_logic); end component;
begin
  u_x : entity work.mid port map (ca => ca, cb => cb, d => d0, q => q0);
  u_x_c : comp port map (ca => ca, cb => cb, d => d0, q => q1);
  u_x_m : comp2 port map (ca => ca, cb => cb, d => d0, q => q2);
end architecture;
configuration cfg of top is
  for rtl
    for u_x_c : comp use entity work.leaf_a(rtl); end for;
    for u_x_m : comp2 use entity work.mid(rtl); end for;
  end for;
end configuration;
