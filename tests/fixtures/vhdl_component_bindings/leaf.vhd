-- Entities with a crossing each, of a net that no other one has (#686).
library ieee; use ieee.std_logic_1164.all;
entity leaf_e is port (ca, cb, d : in std_logic; q : out std_logic); end;
architecture rtl of leaf_e is signal e_l : std_logic;
begin
  process (ca) begin if rising_edge(ca) then e_l <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= e_l; end if; end process;
end;
library ieee; use ieee.std_logic_1164.all;
entity leaf_f is port (ca, cb, d : in std_logic; q : out std_logic); end;
architecture rtl of leaf_f is signal f_l : std_logic;
begin
  process (ca) begin if rising_edge(ca) then f_l <= d; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= f_l; end if; end process;
end;
library ieee; use ieee.std_logic_1164.all;
entity mid_e is port (ca, cb, d : in std_logic; q : out std_logic); end;
architecture str of mid_e is
  component leaf_m is port (ca, cb, d : in std_logic; q : out std_logic); end component;
begin
  k : leaf_m port map (ca => ca, cb => cb, d => d, q => q);
end;
