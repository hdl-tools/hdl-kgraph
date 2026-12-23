-- One extended and one basic signal, both launched on ca and read on cb.
library ieee; use ieee.std_logic_1164.all;
entity leaf is port (ca, cb, d, e : in std_logic; q : out std_logic); end entity;
architecture rtl of leaf is
  signal \N_Ext\ : std_logic;
  signal Plain : std_logic;
begin
  process (ca) begin if rising_edge(ca) then \N_Ext\ <= d; Plain <= e; end if; end process;
  process (cb) begin if rising_edge(cb) then q <= \N_Ext\ xor Plain; end if; end process;
end architecture;
library ieee; use ieee.std_logic_1164.all;
entity top is port (ca, cb, d0, e0 : in std_logic; q0 : out std_logic); end entity;
architecture rtl of top is
begin
  U_X : entity work.leaf port map (ca => ca, cb => cb, d => d0, e => e0, q => q0);
end architecture;
