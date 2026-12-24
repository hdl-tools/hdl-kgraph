-- #479: the VHDL twin of base.sv, with an extended name.
library ieee;
use ieee.std_logic_1164.all;
entity leaf is
  port (ca, cb, d, s : in std_logic; q : out std_logic);
end entity;
architecture rtl of leaf is
  signal a_q, sel, m : std_logic;
begin
  process (ca) begin
    if rising_edge(ca) then a_q <= d; end if;
  end process;
  process (cb) begin
    if rising_edge(cb) then sel <= s; end if;
  end process;
  m <= a_q when sel = '1' else '0';
  process (cb) begin
    if rising_edge(cb) then q <= m; end if;
  end process;
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity mid is
  port (ca, cb, d, s : in std_logic);
end entity;
architecture rtl of mid is
begin
  U: entity work.leaf port map (ca => ca, cb => cb, d => d, s => s, q => open);
  V: entity work.leaf port map (ca => ca, cb => cb, d => d, s => s, q => open);
  \Ue\: entity work.leaf port map (ca => ca, cb => cb, d => d, s => s, q => open);
end architecture;

library ieee;
use ieee.std_logic_1164.all;
entity top is
  port (ca, cb, d, s : in std_logic);
end entity;
architecture rtl of top is
begin
  M: entity work.mid port map (ca => ca, cb => cb, d => d, s => s);
  GEN: for i in 0 to 1 generate
    W: entity work.leaf port map (ca => ca, cb => cb, d => d, s => s, q => open);
  end generate;
end architecture;
